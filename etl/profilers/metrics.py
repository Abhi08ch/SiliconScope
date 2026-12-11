"""Exact per-table metrics. Archive callers supply one date partition at a time."""
from array import array
from collections import Counter, defaultdict
from datetime import date, datetime
from functools import lru_cache
from itertools import groupby
import json
import math
import random
import re
from statistics import median

import numpy as np


@lru_cache(maxsize=32768)
def parse_day(value):
    for pattern, fmt in [(r"\d{4}-\d\d-\d\d", "%Y-%m-%d"), (r"\d\d-\d\d-\d{4}", "%d-%m-%Y"),
                         (r"\d{8}", "%Y%m%d"), (r"\d{4}-\d\d", "%Y-%m"), (r"[A-Za-z]+ \d{4}", "%B %Y")]:
        if re.fullmatch(pattern, value):
            try:
                return datetime.strptime(value, fmt).date().isoformat()
            except ValueError:
                return None
    return None


@lru_cache(maxsize=65536)
def number(value):
    if not value:
        return None, "missing"
    if not re.fullmatch(r"\$?[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d*)?(?:[Ee][+-]?\d+)?", value):
        if value.lower() in ("nan", "inf", "-inf", "+inf", "infinity", "-infinity"):
            return None, "nonfinite"
        return None, "malformed"
    result = float(value.replace("$", "").replace(",", ""))
    return (result, "valid") if math.isfinite(result) else (None, "nonfinite")


def month_index(day):
    return int(day[:4]) * 12 + int(day[5:7]) - 1


def coverage(days):
    if not days:
        return {}
    ordered = sorted(days)
    monthly, yearly = Counter(), Counter()
    for day, count in days.items():
        monthly[day[:7]] += count
        yearly[day[:4]] += count
    months = {month_index(day) for day in monthly}
    absent = sorted(set(range(min(months), max(months) + 1)) - months)
    runs = [len(list(group)) for _, group in groupby(enumerate(sorted(months)), lambda x: x[1]-x[0])]
    ordinals = [date.fromisoformat(day).toordinal() for day in ordered]
    gaps = [b-a for a,b in zip(ordinals, ordinals[1:])]
    return dict(first=ordered[0], last=ordered[-1], distinct_dates=len(days), distinct_months=len(months),
                monthly=dict(sorted(monthly.items())), yearly=dict(sorted(yearly.items())),
                missing_months=[f"{m//12:04}-{m%12+1:02}" for m in absent], longest_month_run=max(runs),
                longest_daily_run=max(len(list(g)) for _,g in groupby(enumerate(ordinals), lambda x:x[1]-x[0])),
                median_spacing_days=median(gaps) if gaps else None, largest_spacing_days=max(gaps, default=None))


def literal(value):
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))
    return "" if value is None else str(value).strip()


class NumericSummary:
    """Exact extrema, count and sum plus a bounded reproducible quantile sample."""
    limit = 8192

    def __init__(self):
        self.sample = array("d")
        self.count = 0
        self.total = 0.0
        self.low = math.inf
        self.high = -math.inf

    def add(self, value, rng):
        self.count += 1
        self.total += value
        self.low = min(self.low, value)
        self.high = max(self.high, value)
        if self.count <= self.limit:
            self.sample.append(value)
        else:
            slot = rng.randrange(self.count)
            if slot < self.limit:
                self.sample[slot] = value

    def report(self):
        if not self.count:
            return None
        v = np.asarray(self.sample)
        q = np.percentile(v, [5, 25, 50, 75, 95])
        spread = q[3] - q[1]
        return dict(min=self.low, max=self.high, mean=self.total/self.count, median=float(q[2]),
                    p05=float(q[0]), p95=float(q[4]), finite_count=self.count, quantile_sample=len(v),
                    quantile_method="exact" if self.count == len(v) else "approximate seeded reservoir",
                    sample_outside_3iqr=int(((v < q[1]-3*spread) | (v > q[3]+3*spread)).sum()) if spread else None)


class Table:
    def __init__(self, window):
        self.window = window
        self.rng = random.Random(2026)
        self.rows = self.exact = self.duplicates = self.conflicts = self.incomplete_keys = 0
        self.present = Counter()
        self.types = defaultdict(set)
        self.dimensions = defaultdict(Counter)
        self.numeric = defaultdict(Counter)
        self.dates = Counter()
        self.date_status = Counter()
        self.series = {}
        self.has_key = False

    def batch(self, records, *, date_field=None, keys=(), dimensions=(), measures=(), numeric=(),
              groups=(), currency="unknown", unit="unknown", nonprice=(), integers=()):
        """Key comparisons apply within one complete CSV/table or disjoint snapshot partition."""
        seen, key_values, conflicts = set(), {}, set()
        self.has_key |= bool(keys)
        for original in records:
            row = {k: literal(v) for k,v in original.items()}
            self.rows += 1
            signature = tuple(sorted((k, type(v).__name__, json.dumps(v, sort_keys=True) if isinstance(v, (list, dict)) else v)
                                     for k, v in original.items()))
            self.exact += signature in seen
            seen.add(signature)
            if keys:
                key = tuple(row.get(k, "") for k in keys)
                if not all(key):
                    self.incomplete_keys += 1
                elif key in key_values:
                    self.duplicates += 1
                    if signature != key_values[key]:
                        conflicts.add(key)
                else:
                    key_values[key] = signature
            for k,v in row.items():
                types = self.types[k]
                if v:
                    self.present[k] += 1
                    if isinstance(original[k], (dict,list)):
                        types.add("structured")
                    elif k == date_field:
                        types.add("date" if parse_day(v) else "text")
                    elif k in measures or k in numeric:
                        types.add("numeric" if number(v)[1]=="valid" else "text")
                    else:
                        types.add("text")
            day = parse_day(row.get(date_field, "")) if date_field else None
            if day:
                self.dates[day] += 1
            inside = bool(day and self.window[0] <= day <= self.window[1])
            status = "not_applicable" if not date_field else ("inside" if inside else "outside") if day else ("invalid" if row.get(date_field) else "missing")
            self.date_status[status] += 1
            for k in dimensions:
                self.dimensions[k][row.get(k) or "(missing)"] += 1
            for k in (*measures, *numeric):
                value, state = number(row.get(k, ""))
                if k in integers and row.get(k, "").startswith("$"):
                    value, state = None, "malformed"
                counts = self.numeric[k]
                counts[state] += 1
                if value is not None:
                    if value <= 0:
                        counts["nonpositive"] += 1
                    if k in integers and (value < 0 or not value.is_integer()):
                        counts["invalid_quantity"] += 1
                if k not in measures:
                    continue
                ident = tuple((g,row.get(g) or "(missing)") for g in groups)
                denomination = row.get("currency") or currency
                measurement = row.get("unit") or (unit.get(k,k) if isinstance(unit,dict) else unit)
                key = (ident,k,denomination,measurement)
                if key not in self.series:
                    self.series[key] = [NumericSummary(), Counter(), Counter(), 0]
                values, dates, usable, count = self.series[key]
                self.series[key][3] = count+1
                if day:
                    dates[day] += 1
                if value is not None:
                    values.add(value, self.rng)
                    if inside and (k in nonprice or value > 0):
                        usable[day] += 1
        self.conflicts += len(conflicts)

    def report(self):
        series = []
        units = defaultdict(Counter)
        currencies = defaultdict(Counter)
        for (ident,field,currency,unit),(values,days,usable,count) in self.series.items():
            units[field][unit] += count
            currencies[field][currency] += count
            stats = values.report()
            c = coverage(usable)
            spacing = c.get("median_spacing_days")
            frequency = ("insufficient dates" if spacing is None else "daily" if spacing == 1 else
                         "weekly" if spacing == 7 else "monthly" if 28 <= spacing <= 31 else "irregular")
            series.append(dict(observed_frequency_by_median_spacing=frequency, group=dict(ident),field=field,currency=currency,unit=unit,rows=count,
                               coverage=coverage(days),valid_in_window=sum(usable.values()),statistics=stats,
                               backtest_screen=bool(c.get("longest_month_run",0)>=24 or c.get("longest_daily_run",0)>=90),
                               annual_seasonality_history=c.get("longest_month_run",0)>=24,
                               usable_window_coverage=c))
        return dict(rows=self.rows,columns={k:dict(inferred_types=sorted(v) or ["unknown"],missing=self.rows-self.present[k],
                    missing_pct=round(100*(self.rows-self.present[k])/self.rows,3)) for k,v in self.types.items()},
                    exact_duplicates=self.exact,key_duplicates=self.duplicates if self.has_key else None,
                    conflicting_keys=self.conflicts if self.has_key else None,incomplete_keys=self.incomplete_keys if self.has_key else None,
                    dates=self.date_status,coverage=coverage(self.dates),dimensions=dict(self.dimensions),
                    measurement_unit_counts_by_field=dict(units),currency_counts_by_field=dict(currencies),
                    numerical_validation=dict(self.numeric),series=series)

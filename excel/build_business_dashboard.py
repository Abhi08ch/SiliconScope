"""Build and verify the SiliconScope Excel business dashboard from live reporting views."""
import argparse
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.table import Table, TableStyleInfo
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
from etl.mysql_warehouse import engine, ident, load_contract, server, table_counts, safe_error
from etl.core.records import write_json


OUTPUT = "SiliconScope_Business_Analytics_Dashboard.xlsx"
TABS = {
    "rpt_table_coverage":("Data Coverage Source","tblSourceCoverage"),
    "rpt_gpu_condition_month":("Data GPU Cohorts","tblGPUCohorts"),
    "rpt_aud_retailer_daily_spread":("Data AUD Spreads","tblAUDSpreads"),
    "rpt_pricify_latest_available":("Data Latest Quotes","tblLatestQuotes"),
    "rpt_gpu_msrp_premium":("Data MSRP Premium","tblMSRPPremium"),
    "rpt_monthly_memory_series":("Data Monthly Series","tblMonthlySeries"),
    "rpt_current_monthly_candidates":("Data Current Candidates","tblCurrentCandidates"),
    "rpt_pricify_published_indices":("Data Published Indices","tblPublishedIndices"),
    "rpt_memradar_matched_changes":("Data Matched Changes","tblMatchedChanges"),
}
NAVY, BLUE, TEAL = "0C1B31", "2679C8", "0F9F95"
INK, MUTED, PALE = "182C43", "526C86", "EAF3FB"
DATE, MONTH, NUMBER, PERCENT = "yyyy-mm-dd", "mmm yyyy", "#,##0.00", "0.00%;[Red](0.00%);0.00%"
PERCENT_POINTS = '0.00"%"'


def ordinary_value(value):
    if isinstance(value,Decimal):
        return float(value)
    return value


def extract(connection, catalogue, tables):
    """Read reporting views and validate their row counts and keys against live SQL."""
    before = {k:table_counts(connection,k) for k in tables}
    datasets = {}
    reconciliation = {}
    for view in TABS:
        contract = catalogue[view]
        expected = [c["name"] for c in contract["columns"]]
        sql_count = connection.exec_driver_sql(f"SELECT COUNT(*) FROM {ident(view)}").scalar_one()
        result = connection.exec_driver_sql(f"SELECT * FROM {ident(view)}")
        if list(result.keys()) != expected:
            raise ValueError(f"{view}: live columns differ from the catalogue")
        rows = [dict(row) for row in result.mappings()]
        keys = [tuple(row[k] for k in contract["candidate_key"]) for row in rows]
        if len(rows)!=sql_count or len(set(keys))!=len(rows) or any(None in key for key in keys):
            raise ValueError(f"{view}: row count or grain mismatch")
        datasets[view] = sorted(rows,key=lambda row:tuple(row[k] for k in contract["candidate_key"]))
        reconciliation[view] = dict(mysql_rows=sql_count,extracted_rows=len(rows),unique_keys=len(set(keys)),
                                    phase8_catalogue_rows=contract["row_count"])
    after = {k:table_counts(connection,k) for k in tables}
    if before!=after:
        raise ValueError("Warehouse source counts changed during extraction")
    for name,info in tables.items():
        expected=(info["row_count"],info["eligibility_counts"].get("headline_eligible",0))
        if after[name]!=expected:
            raise ValueError(f"{name}: warehouse source counts differ from load catalogue")
    return datasets,reconciliation,after


def verify_retail(connection, spreads):
    """Show the underlying retailers only after both dates match the published spread."""
    rows = connection.execute(text(
        "SELECT dataset_id,product_id,observation_date,retailer,price,availability,market,currency,`condition` AS product_condition "
        "FROM pricedrift_cleaned WHERE dataset_id=:dataset AND product_id=:pid AND headline_eligible=1 "
        "AND observation_date BETWEEN :start AND :end AND availability='in_stock' ORDER BY observation_date,price,retailer"),
        dict(dataset="gpu_amd",pid="eccb451e57a8f026192b",start=date(2026,11,7),end=date(2026,11,8))).mappings().all()
    groups=defaultdict(list)
    for row in rows:
        groups[row["observation_date"]].append(dict(row))
    evidence=[]
    for day,offers in sorted(groups.items()):
        if len(offers)!=2 or len({r["retailer"] for r in offers})!=2:
            raise ValueError("Retail case does not identify two independent offers")
        if any((r["market"],r["currency"],r["product_condition"])!=("Australia","AUD","new") for r in offers):
            raise ValueError("Retail case basis differs across offers")
        low,high=offers
        spread=high["price"]-low["price"]
        if not any(
            (r["dataset_id"],r["product_id"],r["observation_date"],r["market"],r["currency"],r["product_condition"],
             r["lowest_price"],r["highest_price"],r["retailer_spread"])
            ==(low["dataset_id"],low["product_id"],day,"Australia","AUD","new",low["price"],high["price"],spread)
            for r in spreads
        ):
            raise ValueError("Raw offer evidence does not match retailer spread")
        evidence.append(dict(day=day,low_retailer=low["retailer"],low=low["price"],
                             high_retailer=high["retailer"],high=high["price"],spread=spread))
    if set(groups)!={date(2026,11,7),date(2026,11,8)}:
        raise ValueError("Retail case lacks one of the two documented dates")
    return evidence


def safe_text(cell,value):
    if isinstance(value,str):
        cell.value=ILLEGAL_CHARACTERS_RE.sub("",value)
        # Source text stays text even when a retailer's label begins with '='.
        cell.data_type="s"
    else:
        cell.value=ordinary_value(value)


def style_cell(cell,bg=None,color=INK,bold=False,size=11):
    cell.font=Font(name="Aptos",size=size,color=color,bold=bold)
    if bg:
        cell.fill=PatternFill("solid",fgColor=bg)
    cell.alignment=Alignment(vertical="center",wrap_text=True)


def block(sheet,start,end,label,*,bg=NAVY,color="FFFFFF",size=14,bold=True):
    sheet.merge_cells(f"{start}:{end}")
    c=sheet[start]
    safe_text(c,label)
    style_cell(c,bg,color,bold,size)
    return c


def title(sheet,heading,subtitle,dark=False):
    sheet.sheet_view.showGridLines=False
    sheet.sheet_view.zoomScale=90
    sheet.sheet_properties.tabColor=TEAL if dark else BLUE
    block(sheet,"A1","N2",heading,size=23)
    block(sheet,"A3","N4",subtitle,bg=NAVY if dark else PALE,color="BBD3EA" if dark else MUTED,size=11,bold=False)
    for i in range(1,15):
        sheet.column_dimensions[get_column_letter(i)].width=11.8
    if dark:
        for row in sheet.iter_rows(min_row=1,max_row=48,max_col=14):
            for cell in row:
                cell.fill=PatternFill("solid",fgColor=NAVY)


def grid(sheet,row,headers,values,formats=None,name=None,col=1):
    for j,label in enumerate(headers,col):
        c=sheet.cell(row,j,label)
        style_cell(c,BLUE,"FFFFFF",True)
    for i,record in enumerate(values,row+1):
        for j,value in enumerate(record,col):
            c=sheet.cell(i,j)
            safe_text(c,value)
            style_cell(c,"F0F6FC" if i%2==0 else "FFFFFF")
            if formats and formats[j-col]:
                c.number_format=formats[j-col]
    if name and values:
        ref=f"{get_column_letter(col)}{row}:{get_column_letter(col+len(headers)-1)}{row+len(values)}"
        table=Table(displayName=name,ref=ref)
        table.tableStyleInfo=TableStyleInfo(name="TableStyleMedium2",showRowStripes=True)
        sheet.add_table(table)


def export_data(book,datasets,catalogue):
    for view,(name,table) in TABS.items():
        rows=datasets[view]
        schema=catalogue[view]["columns"]
        labels=[c["name"] for c in schema]
        sheet=book.create_sheet(name)
        sheet.sheet_view.showGridLines=False
        sheet.freeze_panes="B5"
        sheet.sheet_properties.tabColor="85A9C9"
        block(sheet,"A1",f"{get_column_letter(len(labels))}2",view,size=17)
        block(sheet,"A3",f"{get_column_letter(len(labels))}3",catalogue[view]["grain"],bg=PALE,color=MUTED,size=11,bold=False)
        formats=[]
        for column in schema:
            name=column["name"]
            fmt=(MONTH if name=="month_start" else DATE) if column["data_type"]=="date" else (
                PERCENT_POINTS if name.endswith("_pct") else NUMBER if column["data_type"].startswith(("decimal","double")) else None)
            formats.append(fmt)
        grid(sheet,4,labels,[tuple(x[k] for k in labels) for x in rows],formats,table)
        sheet.row_dimensions[4].height=30
        for i,k in enumerate(labels,1):
            sample=max((len(str(r[k])) for r in rows[:200] if isinstance(r[k],str)),default=0)
            sheet.column_dimensions[get_column_letter(i)].width=max(14,min(48,max(len(k)+3,sample+2)))


def make_chart(sheet,source,anchor,heading,row,end,start_col,last_col,kind="line",units="",fmt=None,legend=True,width=19):
    chart = LineChart() if kind=="line" else BarChart()
    if kind!="line":
        chart.type="bar" if kind=="bar" else "col"
        chart.overlap=0
        chart.gapWidth=60
    chart.title=heading
    chart.width,chart.height=width,9.5
    chart.display_blanks="gap"
    chart.add_data(Reference(source,min_col=start_col+1,max_col=last_col,min_row=row,max_row=end),titles_from_data=True)
    chart.set_categories(Reference(source,min_col=start_col,min_row=row+1,max_row=end))
    # Excel's value axis is called y_axis by openpyxl even for horizontal bars.
    chart.y_axis.title=units
    if fmt:
        chart.y_axis.numFmt=fmt
    if legend:
        chart.legend.position="b"
    else:
        chart.legend=None
    for i,series in enumerate(chart.series):
        color=(BLUE,TEAL,"7FB7E9","627D9A")[i%4]
        if kind=="line":
            series.graphicalProperties.line.solidFill=color
            series.graphicalProperties.line.width=25400
        else:
            series.graphicalProperties.solidFill=color
            series.graphicalProperties.line.noFill=True
    sheet.add_chart(chart,anchor)


def monthly_panel(rows,segments):
    selected=defaultdict(dict)
    for r in rows:
        if (r["dataset_id"],r["market"],r["currency"],r["measurement_unit"])==(
            "memradar_price_index_monthly","United States","USD","median USD per GB") and r["series_id"] in segments:
            selected[r["month_start"]][r["series_id"]]=r["price_value"]
    return [(day,*(selected[day].get(k) for k in segments)) for day in sorted(selected)[-24:]]


def change_pct(current,prior):
    return (current/prior-1) if current is not None and prior not in (None,0) else None


def latest_movement(rows,chooser):
    selected={r["month_start"]:r["price_value"] for r in rows if chooser(r)}
    latest=max(selected)
    prior=date(latest.year-(latest.month==1),12 if latest.month==1 else latest.month-1,1)
    return latest,selected[latest],change_pct(selected[latest],selected.get(prior))


def case_gpu(rows):
    latest=max(r["month_start"] for r in rows)
    groups=defaultdict(dict)
    for r in rows:
        if r["month_start"]==latest and r["product_condition"] in ("new","used"):
            key=tuple(r[k] for k in ("dataset_id","chipset","brand","marketplace","market","currency"))
            groups[key][r["product_condition"]]=r
    comparable=[(key,v) for key,v in groups.items() if set(v)=={"new","used"} and
                min(r["observations"] for r in v.values())>=20]
    return sorted(comparable,key=lambda x:(-sum(r["observations"] for r in x[1].values()),x[0]))


def kpi(sheet,left,right,row,label,value,fmt=None):
    block(sheet,f"{left}{row}",f"{right}{row}",label,bg="183553",color="C1D7EB",size=10)
    c=block(sheet,f"{left}{row+1}",f"{right}{row+2}",value,bg="183553",size=21)
    if isinstance(value,str) and value.startswith("="):
        c.value=value
    if fmt:
        c.number_format=fmt


def native_dropdown(sheet,address,values):
    rule=DataValidation(type="list",formula1='"'+",".join(values)+'"',allow_blank=False)
    rule.showErrorMessage=True
    rule.errorTitle="Choose a listed value"
    rule.error="Use the dropdown to select a supported category."
    sheet.add_data_validation(rule)
    rule.add(address)



def build_book(datasets,catalogue,evidence,counts):
    book=Workbook()
    book.remove(book.active)
    names=("Executive Dashboard","RAM and Storage","GPU Intelligence","Retailer Analysis","Market Indices",
           "Product Intelligence","Data Coverage","Methodology")
    executive,ram,gpu,retail,index,product,quality,method=[book.create_sheet(name) for name in names]
    charts=book.create_sheet("Chart Data")
    charts.freeze_panes="B2"
    charts.sheet_view.showGridLines=False
    export_data(book,datasets,catalogue)
    ram_data=monthly_panel(datasets["rpt_monthly_memory_series"],("ddr4","ddr5"))
    ssd_data=monthly_panel(datasets["rpt_monthly_memory_series"],("nvme_ssd","sata_ssd"))
    series=datasets["rpt_monthly_memory_series"]
    matched=sorted(datasets["rpt_memradar_matched_changes"],key=lambda r:r["median_change_pct"],reverse=True)
    gpu_groups=case_gpu(datasets["rpt_gpu_condition_month"])
    key,cohort=gpu_groups[0]
    _,chipset,brand,marketplace,market,currency=key
    cohort_end=max(r["last_observation"] for r in cohort.values())
    cpu_index=[r for r in datasets["rpt_pricify_published_indices"] if r["index_id"]=="cpu" and r["chained_value"] is not None]
    index_change=change_pct(cpu_index[-1]["chained_value"],cpu_index[0]["chained_value"])
    month,ddr5,mom=latest_movement(series,lambda r:r["dataset_id"]=="memradar_price_index_monthly" and
                                  r["series_id"]=="ddr5" and r["measurement_unit"]=="median USD per GB")
    coverage_formats=[DATE,NUMBER,NUMBER]
    grid(charts,1,["Month","DDR4","DDR5"],ram_data,coverage_formats)
    grid(charts,1,["Month","NVMe","SATA"],ssd_data,coverage_formats,col=5)
    grid(charts,1,["Segment","Median YoY"],[(r["segment"],r["median_change_pct"]/100) for r in matched],[None,PERCENT],col=9)
    grid(charts,1,["Condition","Mean asking price"],[(c,cohort[c]["mean_price"]) for c in ("new","used")],
         [None,NUMBER],col=12)
    grid(charts,1,["Day","Pricify CPU index"],[(r["observation_date"],r["chained_value"]) for r in cpu_index],
         [DATE,NUMBER],col=15)

    title(executive,"SiliconScope | Business Analytics",
          "Reporting warehouse through 30 Nov 2026   /   Price movements retain their source, market and unit",True)
    kpi(executive,"A","D",6,"SOURCE RECORDS","=SUM(tblSourceCoverage[loaded_records])","#,##0")
    kpi(executive,"F","I",6,"REPORTING DATASETS",len(TABS),"0")
    kpi(executive,"K","N",6,"HEADLINE SOURCE ROWS","=SUM(tblSourceCoverage[headline_records])","#,##0")
    kpi(executive,"A","D",10,"DDR5  /  US  /  NOV",ddr5,'"USD "0.00"/GB"')
    kpi(executive,"F","I",10,"DDR5 CHANGE  /  VS PRIOR MONTH",mom,PERCENT)
    kpi(executive,"K","N",10,"PRICIFY CPU INDEX MOVE",index_change,PERCENT)
    block(executive,"A14","N15",
          f"Coverage: {len(counts)} source tables reconciled. Latest GPU cohort: {cohort_end:%d %b %Y}. "
          f"Pricify CPU index: {cpu_index[0]['observation_date']:%d %b}–{cpu_index[-1]['observation_date']:%d %b %Y}.",
          bg=NAVY,color="C1D7EB",size=10,bold=False)
    make_chart(executive,charts,"A17","US memory | median price per GB",1,len(ram_data)+1,1,3,units="USD / GB",width=14.4)
    make_chart(executive,charts,"H17","MemRadar | matched-product YoY",1,len(matched)+1,9,10,"col","Percentage change",PERCENT,False,width=14.4)
    make_chart(executive,charts,"A36",f"{chipset} | {brand} {marketplace} asking price",1,3,12,13,"bar",f"{currency} / listing",legend=False,width=14.4)
    make_chart(executive,charts,"H36","US CPU | Pricify chained index",1,len(cpu_index)+1,15,16,units="Index points",legend=False,width=14.4)
    block(executive,"A55","N56","GPU market unverified. Asking-price observations can recur on different dates. "
          "Matched changes track products against their own prior prices.",bg=NAVY,color="C1D7EB",size=10,bold=False)

    title(ram,"RAM & Storage Intelligence","MemRadar US median USD/GB  /  same measure within DDR and SSD comparisons")
    make_chart(ram,charts,"A6","DDR4 and DDR5",1,len(ram_data)+1,1,3,units="USD / GB",width=14.4)
    make_chart(ram,charts,"H6","NVMe and SATA SSD",1,len(ssd_data)+1,5,7,units="USD / GB",width=14.4)
    block(ram,"A25","N26","Monthly catalog composition can change. The charts preserve missing values. "
          "The source tables also retain the distinct matched-product percentages and product counts.",bg=PALE,color=MUTED,size=11)

    title(gpu,"GPU Intelligence",f"HardwareDeals  /  {marketplace}  /  market {market}  /  asking prices by condition")
    grid(gpu,7,["Chipset","Brand","Marketplace","New mean","Used mean","New n","Used n","Through"],
        [(k[1],k[2],k[3],v["new"]["mean_price"],v["used"]["mean_price"],v["new"]["observations"],
          v["used"]["observations"],max(r["last_observation"] for r in v.values()))
         for k,v in gpu_groups if k[4:]==(market,currency)][:12],
         [None,None,None,f'"{currency} "0.00',f'"{currency} "0.00',"#,##0","#,##0",DATE])
    make_chart(gpu,charts,"A23",f"{chipset} | new versus used",1,3,12,13,"bar",f"{currency} / listing",legend=False)
    block(gpu,"I8","N12","Price comparisons use the same chipset, source brand, marketplace, currency and month. "
          "The latest month may be partial. Neither condition incorporates sales completion.",bg=PALE,color=MUTED,size=11)
    block(gpu,"I14","N18","See Data MSRP Premium for retailer-feed offers paired to the source’s cited model and VRAM reference. "
          "Partner-board prices can differ from the launch base price.",bg=PALE,color=MUTED,size=11)

    title(retail,"Retailer Analysis","Australia / AUD per new item / known in stock on the same observation day")
    block(retail,"A6","N7","Sapphire Radeon Pulse RX 9060 XT Gaming OC 16GB  |  PriceDrift source offer verification",
          bg=PALE,color=INK,size=12)
    grid(retail,9,["Date","Low retailer","Low AUD","High retailer","High AUD","Spread AUD"],
        [(r["day"],r["low_retailer"],r["low"],r["high_retailer"],r["high"],r["spread"]) for r in evidence],
        [DATE,None,NUMBER,None,NUMBER,NUMBER],name="tblRetailCase")
    for i in (10,11):
        retail[f"F{i}"]=f"=E{i}-C{i}"
    retail.column_dimensions["B"].width=18
    retail.column_dimensions["D"].width=23
    block(retail,"A13","N14","Both retailers are present and marked in stock on each date. The observed spread repeats across both dates.",bg=PALE,color=MUTED,size=11)
    top=sorted(datasets["rpt_aud_retailer_daily_spread"],key=lambda r:(-r["retailer_spread"],r["observation_date"],r["product_id"]))[:15]
    grid(retail,17,["Observation","Dataset","Category","Product","Retailers","Spread AUD","Rank"],
        [(r["observation_date"],r["dataset_id"],r["category"],r["product_name"],r["retailers"],r["retailer_spread"],None)
         for r in top],[DATE,None,None,None,"0",NUMBER,"0"],name="tblTopSpreads")
    retail.column_dimensions["D"].width=52
    for i in range(18,18+len(top)):
        retail[f"G{i}"]=f"=RANK(F{i},$F$18:$F${17+len(top)},0)"
        retail.row_dimensions[i].height=28
    retail.conditional_formatting.add(f"F18:F{17+len(top)}",ColorScaleRule(
        start_type="min",start_color="EEF6FC",end_type="max",end_color="1B9C93"))

    title(index,"Market Indices","Published values and paired-product changes keep their original methods and scales")
    make_chart(index,charts,"A6","Pricify CPU | US chain index",1,len(cpu_index)+1,15,16,units="Index points",legend=False,width=14.4)
    make_chart(index,charts,"H6","MemRadar | matched November YoY",1,len(matched)+1,9,10,"col","Percentage change",PERCENT,False,width=14.4)
    grid(index,26,["Segment","Base month","Comparison month","Pairs","Median YoY","p25","p75"],
        [(r["segment"],r["base_month"],r["comparison_month"],r["pair_count"],r["median_change_pct"]/100,
          r["p25_change_pct"]/100,r["p75_change_pct"]/100) for r in matched],[None,None,None,"0",PERCENT,PERCENT,PERCENT])
    block(index,"A33","N34","Percentages in the displayed table are divided by 100 for Excel formatting. Data Matched Changes retains source percentage points.",
          bg=PALE,color=MUTED,size=10,bold=False)

    title(product,"Product Intelligence","Pricify  /  USD daily lows  /  latest verified in-stock observation per product")
    product["A7"]="Category"
    product["C7"]="SSD"
    style_cell(product["C7"],"BFE9E6",INK,True)
    native_dropdown(product,"C7",["CPU","GPU","HDD","RAM","SSD"])
    product["A9"]="Products in category"
    product["D9"]='=COUNTIFS(tblLatestQuotes[category],C7,tblLatestQuotes[market],"United States",tblLatestQuotes[currency],"USD")'
    product["A11"]="Observed from"
    product["D11"]=min(r["observation_date"] for r in datasets["rpt_pricify_latest_available"])
    product["D11"].number_format=DATE
    product["H11"]="Observed through"
    product["K11"]=max(r["observation_date"] for r in datasets["rpt_pricify_latest_available"])
    product["K11"].number_format=DATE
    product["A13"]="Product ID lookup"
    product["D13"]=str(datasets["rpt_pricify_latest_available"][0]["product_id"])
    product["D13"].number_format="@"
    style_cell(product["D13"],"BFE9E6",INK,True)
    product["A15"]="Latest low USD"
    product["D15"]='=IF(COUNTIF(tblLatestQuotes[product_id],D13)=1,IFERROR(INDEX(tblLatestQuotes[price],MATCH(D13,tblLatestQuotes[product_id],0)),"ID unavailable"),"ID missing or ambiguous")'
    product["D15"].number_format='"USD "0.00'
    product["A17"]="Category and date count"
    product["D17"]='=COUNTIFS(tblLatestQuotes[category],C7,tblLatestQuotes[observation_date],">="&D11,tblLatestQuotes[observation_date],"<="&K11)'
    product["A19"]="Lookup date"
    product["D19"]='=IF(COUNTIF(tblLatestQuotes[product_id],D13)=1,IFERROR(INDEX(tblLatestQuotes[observation_date],MATCH(D13,tblLatestQuotes[product_id],0)),"Lookup error"),"ID missing or ambiguous")'
    product["D19"].number_format=DATE
    block(product,"A22","N24","Edit the category or date bounds to count latest quotes. Enter a Pricify product ID as text for the lookup. "
          "Filter Data Latest Quotes for full product details and observation dates.",bg=PALE,color=MUTED,size=11)
    product.column_dimensions["A"].width=28
    product.column_dimensions["D"].width=22

    title(quality,"Data Coverage","Additive source-row counts and snapshot freshness")
    grid(quality,7,["Source table","Loaded records","Headline records","Headline share"],
        [(r["table_id"],r["loaded_records"],r["headline_records"],r["headline_share_pct"]/100)
         for r in datasets["rpt_table_coverage"]],[None,"#,##0","#,##0",PERCENT],name="tblCoverageReview")
    quality.column_dimensions["A"].width=42
    for col in ("B","C","D"):
        quality.column_dimensions[col].width=20
    summary_row=8+len(datasets["rpt_table_coverage"])
    quality.cell(summary_row,1,"Tables with headline rows")
    quality.cell(summary_row,2,'=COUNTIFS(tblSourceCoverage[headline_records],">0")')
    quality.cell(summary_row+1,1,"Loaded rows in headline-enabled tables")
    quality.cell(summary_row+1,2,'=SUMIFS(tblSourceCoverage[loaded_records],tblSourceCoverage[headline_records],">0")').number_format="#,##0"
    block(quality,"A33","N36","Counts can be added within the manifest’s published source records. Headline rows span distinct observation grains "
          "and must retain their source limitations. See Methodology for freshness and verification caveats.",bg=PALE,color=MUTED,size=11)

    title(method,"Methodology and Refresh","Workbook usage, analytical boundaries and data refresh")
    instructions=[
        ("Refresh from MySQL","Run ../venv/Scripts/python.exe -B excel/build_business_dashboard.py from the inner project root."),
        ("Workbook connection","The delivered workbook is an Excel snapshot. Python queries the live views and rebuilds its tables. The workbook stores no MySQL credentials."),
        ("Optional Power Query","In Excel use Data, Get Data, From Database, From MySQL. Install the compatible MySQL connector if prompted. Authenticate separately and select the rpt_ views."),
        ("Tables and filters","The nine Data sheets preserve reporting grain. Use table filters for dates, segments, conditions, markets, currencies and units."),
        ("Market and currency","Unknown is retained as unknown. HardwareDeals USD listings do not establish geography. The Pricify US and PriceDrift Australia views have explicit attribution."),
        ("Price levels and matched changes","MemRadar levels represent a varying tracked catalog. Matched YoY changes compare the same products across months. Published indices have source-specific scales."),
        ("GPU cohorts","One row per reporting cohort and month. Recurring listing observations can contribute across different days. Keep condition and marketplace in the comparison."),
        ("Recent data","Archives have different last observation dates. Check the period and coverage before using a price or index movement."),
        ("Pivot workflow","The native GPU Pivot sheet, when available, summarizes additive listing observations. Use its slicer to select chipsets. To add pivots manually, choose Insert > PivotTable from a Data sheet table."),
        ("Precision","Numeric cells use Excel's numeric representation. Source percent points on Data sheets retain scale, while displayed percent charts use fractions. Blank source measures stay blank."),
    ]
    for row,(heading,body) in enumerate(instructions):
        start=6+row*3
        block(method,f"A{start}",f"C{start+1}",heading,bg=BLUE,size=11)
        block(method,f"D{start}",f"N{start+1}",body,bg=PALE,color=MUTED,size=11,bold=False)
    book.active=0
    return book


def finalize_with_excel(path,status_path,source_root):
    try:
        subprocess.run(["powershell.exe","-NoProfile","-NonInteractive","-ExecutionPolicy","Bypass",
                       "-File",str(source_root/"excel/finalize_dashboard.ps1"),str(path),str(status_path)],
                       check=True,timeout=180,capture_output=True)
        return json.loads(status_path.read_text(encoding="utf-8-sig"))
    except (subprocess.SubprocessError,OSError,ValueError) as exc:
        return dict(desktop_calculated=False,pivot_table=False,pivot_chart=False,slicer=False,
                    warnings=[f"Excel automation unavailable ({type(exc).__name__}). Open and recalculate manually."])


def verify_book(path,datasets,catalogue,desktop,counts,password=None):
    from xml.etree import ElementTree
    book=load_workbook(path,read_only=True)
    formulas=0
    for view,(name,_) in TABS.items():
        sheet=book[name]
        source=datasets[view]
        schema=catalogue[view]["columns"]
        expected_labels=tuple(c["name"] for c in schema)
        header=next(sheet.iter_rows(min_row=4,max_row=4,max_col=len(schema),values_only=True))
        if header!=expected_labels:
            raise ValueError(f"{name}: workbook header mismatch")
        verified=0
        data=sheet.iter_rows(min_row=5,max_col=len(schema))
        for excel_row,records in zip(data,source,strict=True):
            for cell,meta in zip(excel_row,schema,strict=True):
                expected=records[meta["name"]]
                actual=cell.value
                if isinstance(actual,datetime) and isinstance(expected,date) and not isinstance(expected,datetime):
                    actual=actual.date()
                if isinstance(expected,(Decimal,float)):
                    if not isinstance(actual,(float,int)) or abs(float(expected)-actual)>max(1e-10,abs(float(expected))*1e-14):
                        raise ValueError(f"{name}: numeric type or value differs from MySQL")
                elif actual!=expected:
                    raise ValueError(f"{name}: exported date, text or blank differs from MySQL")
                if meta["data_type"]=="date" and not cell.is_date:
                    raise ValueError(f"{name}: Excel date format missing")
                if meta["name"].endswith("_pct") and actual is not None and "%" not in cell.number_format:
                    raise ValueError(f"{name}: percentage scale is not labeled")
            verified+=1
        if verified!=len(source):
            raise ValueError(f"{name}: workbook row count mismatch")
    for name in ("Executive Dashboard","Product Intelligence","Retailer Analysis","Data Coverage"):
        for row in book[name].iter_rows():
            for cell in row:
                if cell.data_type=="f":
                    formulas+=1
                    if "#REF!" in cell.value:
                        raise ValueError("Broken formula reference")
    if formulas<10:
        raise ValueError("Analytical formula coverage is incomplete")
    if desktop["desktop_calculated"]:
        cached=load_workbook(path,read_only=True,data_only=True)
        try:
            source_total=sum(v[0] for v in counts.values())
            headline_total=sum(v[1] for v in counts.values())
            expected={
                ("Executive Dashboard","A7"):source_total,("Executive Dashboard","K7"):headline_total,
                ("Retailer Analysis","F10"):325.5,("Retailer Analysis","F11"):325.5,
                ("Product Intelligence","D9"):sum(r["category"]=="SSD" for r in datasets["rpt_pricify_latest_available"]),
                ("Data Coverage","B28"):sum(v[1]>0 for v in counts.values()),
            }
            for (sheet,cell),expected_value in expected.items():
                if cached[sheet][cell].value!=expected_value:
                    raise ValueError(f"Excel cached formula mismatch in {sheet}/{cell}")
            for name in ("Executive Dashboard","Product Intelligence","Retailer Analysis","Data Coverage"):
                for row in cached[name].iter_rows():
                    for cell in row:
                        if cell.data_type=="e":
                            raise ValueError(f"Recalculated formula error in {name} at {cell.coordinate}: {cell.value}")
        finally:
            cached.close()
    with ZipFile(path) as zipfile:
        members=zipfile.namelist()
        if any(k.startswith(("xl/externalLinks/","xl/connections.xml")) for k in members):
            raise ValueError("Unexpected external link or embedded warehouse connection")
        chart_files=[n for n in members if re.fullmatch(r"xl/charts/chart[0-9]+\.xml",n)]
        for name in chart_files:
            chart=ElementTree.fromstring(zipfile.read(name))
            for item in chart.iter():
                if item.tag.endswith("}f") and item.text:
                    sheet_name,_,target=item.text.rpartition("!")
                    if sheet_name.strip("'") not in book.sheetnames or "#REF!" in target:
                        raise ValueError("Chart references an unknown range or sheet")
        if len(chart_files)<9:
            raise ValueError("Dashboard chart parts are missing")
        if password and len(password)>=8:
            from xml.sax.saxutils import escape
            secrets={password.encode(),escape(password).encode()}
            if any(token in zipfile.read(n) for n in members if n.endswith((".xml",".rels")) for token in secrets):
                raise ValueError("Credential material was detected in the workbook")
        pivot_parts=sum(bool(re.fullmatch(r"xl/pivotTables/pivotTable[0-9]+\.xml",n)) for n in members)
        slicer_parts=sum(bool(re.fullmatch(r"xl/slicers/slicer[0-9]+\.xml",n)) for n in members)
    if bool(pivot_parts)!=bool(desktop["pivot_table"]) or bool(slicer_parts)!=bool(desktop["slicer"]):
        raise ValueError("Native Excel object metadata differs from the saved file")
    summary=dict(sheets=book.sheetnames,charts=len(chart_files),formulas=formulas,
                 verified_workbook_datasets=len(TABS),pivot_parts=pivot_parts,slicer_parts=slicer_parts)
    book.close()
    return summary


def json_ready(item):
    if isinstance(item,dict):
        return {k:json_ready(v) for k,v in item.items()}
    if isinstance(item,list):
        return [json_ready(v) for v in item]
    if isinstance(item,date):
        return item.isoformat()
    if isinstance(item,Decimal):
        return format(item,"f")
    return item


def run(root=ROOT,use_desktop=True):
    from dotenv import dotenv_values
    start=perf_counter()
    tables,_,window=load_contract(root)
    catalogue=json.loads((root/"config/reporting_catalog.json").read_bytes())["views"]
    source_audit=json.loads((root/"reports/sql_analysis_summary.json").read_bytes())
    with engine(root).connect() as connection:
        version=server(connection)
        datasets,reconciliation,counts=extract(connection,catalogue,tables)
        evidence=verify_retail(connection,datasets["rpt_aud_retailer_daily_spread"])
    extraction_seconds=round(perf_counter()-start,3)
    workbook=build_book(datasets,catalogue,evidence,counts)
    output=root/"excel"/OUTPUT
    with TemporaryDirectory(dir=output.parent,ignore_cleanup_errors=True) as temp:
        staged=Path(temp)/OUTPUT
        workbook.save(staged)
        status=finalize_with_excel(staged,Path(temp)/"excel-status.json",root) if use_desktop else dict(
            desktop_calculated=False,pivot_table=False,pivot_chart=False,slicer=False,warnings=["Desktop verification was disabled."])
        checked=verify_book(staged,datasets,catalogue,status,counts,dotenv_values(root/".env").get("DB_PASSWORD"))
        staged.replace(output)
    elapsed=round(perf_counter()-start,3)
    report=dict(workbook=f"excel/{OUTPUT}",bytes=output.stat().st_size,server_version=version,
                analytical_window=window,datasets=reconciliation,retailer_evidence=json_ready(evidence),
                source_records=sum(r[0] for r in counts.values()),headline_records=sum(r[1] for r in counts.values()),
                source_counts_unchanged=True,checks=checked,desktop=status,
                refresh="Python extraction and rebuild. No workbook connections.",
                extraction_seconds=extraction_seconds,execution_seconds=elapsed,errors=[],
                warnings=source_audit["warnings"]+status["warnings"])
    write_json(root/"reports/excel_dashboard_summary.json",report)
    print(f"{output.name}: {output.stat().st_size:,} bytes, {len(TABS)} verified datasets, {elapsed}s",flush=True)
    print(status,flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--no-desktop",action="store_true",help="Skip optional Windows Excel COM finalization")
    args=parser.parse_args()
    try:
        run(use_desktop=not args.no_desktop)
    except Exception as exc:
        hint=str(exc) if isinstance(exc,ValueError) else safe_error(exc)
        raise SystemExit(f"Dashboard build failed: {hint}") from None

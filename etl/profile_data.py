from pathlib import Path

import pandas as pd


# Project paths
ROOT_DIR = Path(__file__).resolve().parents[1]
RAW_DIR = ROOT_DIR / "data" / "raw"
EXCEL_DIR = ROOT_DIR / "excel"

# Load datasets
def load_datasets():

    memory_df = pd.read_csv(
        RAW_DIR / "memory-prices.csv"
    )

    builds_df = pd.read_csv(
        RAW_DIR / "logicalincrements_history_2013_to_2024.csv",
        header=None,
        names=[
            "date_header",
            "tier",
            "graphics",
            "cpu",
            "motherboard",
            "ram",
            "total"
        ],
        dtype=str,
        skip_blank_lines=False,
        keep_default_na=False,
        na_values=[""],
    )

    return {
        "Memory": memory_df,
        "PC_Builds": builds_df
    }


# Generate column-level data profile
def profile_dataset(df):

    profile = pd.DataFrame({
        "Column": df.columns,
        "Data Type": df.dtypes.astype(str).values,
        "Non Null Count": df.notna().sum().values,
        "Missing Count": df.isna().sum().values,
        "Missing Percentage": (
            df.isna().mean() * 100
        ).round(2).values,
        "Unique Values": df.nunique().values
    })

    return profile


# Generate dataset-level summary
def dataset_summary(name, df):

    total_cells = df.shape[0] * df.shape[1]
    missing_cells = df.isna().sum().sum()

    return {
        "Dataset": name,
        "Total Rows": df.shape[0],
        "Total Columns": df.shape[1],
        "Total Cells": total_cells,
        "Missing Cells": missing_cells,
        "Missing Percentage": round(
            missing_cells / total_cells * 100, 2
        ) if total_cells else 0,
        "Exact Duplicate Rows": df.duplicated().sum()
    }


# Generate descriptive statistics
def descriptive_statistics(df):

    return (
        df.describe(include="all")
        .transpose()
        .reset_index()
        .rename(columns={"index": "Column"})
    )


def unique_value_frequencies(df):
    frequencies = []
    for column in df.columns:
        counts = df[column].value_counts(dropna=True)
        frequencies.append(pd.DataFrame({
            "Column": column,
            "Value": counts.index,
            "Frequency": counts.to_numpy(),
        }))
    return pd.concat(frequencies, ignore_index=True)


def dated_header_rows(builds):
    # This headerless CSV stores snapshot markers in its first field.
    mask = builds["date_header"].str.fullmatch(r"[0-9]{8}", na=False)
    headers = builds.loc[mask].copy()
    headers.insert(0, "CSV Record", headers.index + 1)
    return headers


# Display results in terminal
def print_summary(name, df):

    print("\n" + "=" * 60)
    print(f"DATASET: {name}")
    print("=" * 60)

    print(f"Total rows: {df.shape[0]}")
    print(f"Total columns: {df.shape[1]}")
    print(f"Duplicate rows: {df.duplicated().sum()}")

    print("\nMissing values:")
    print(df.isna().sum())

    print("\nData types:")
    print(df.dtypes)

    print("\nFirst five records:")
    print(df.head())


# Export profiling results to Excel
def export_excel_report(datasets):

    output_path = EXCEL_DIR / "Data_Quality_Report.xlsx"

    EXCEL_DIR.mkdir(parents=True, exist_ok=True)
    summaries = [dataset_summary(name, df) for name, df in datasets.items()]

    with pd.ExcelWriter(
        output_path,
        engine="openpyxl"
    ) as writer:

        summary_df = pd.DataFrame(summaries)

        summary_df.to_excel(
            writer,
            sheet_name="Summary",
            index=False
        )

        for name, df in datasets.items():

            profile_dataset(df).to_excel(
                writer,
                sheet_name=f"{name}_Profile",
                index=False
            )

            descriptive_statistics(df).to_excel(
                writer,
                sheet_name=f"{name}_Statistics",
                index=False
            )

            df.head(20).to_excel(
                writer,
                sheet_name=f"{name}_Sample",
                index=False
            )

            unique_value_frequencies(df).to_excel(
                writer, sheet_name=f"{name}_Unique_Values", index=False
            )

        dated_header_rows(datasets["PC_Builds"]).to_excel(
            writer, sheet_name="PC_Builds_Dated_Headers", index=False
        )
        pd.DataFrame([
            ("Rows", "Memory excludes its CSV header. PC_Builds includes all records, including dated markers and fully empty rows."),
            ("Missing", "Memory uses pandas CSV missing-value defaults. PC_Builds counts empty fields as missing and preserves other text."),
            ("Duplicates", "Counts repeat occurrences of identical loaded rows after the first, including repeated empty records."),
            ("Types and statistics", "Memory uses pandas type inference. PC_Builds keeps source fields as text, so its statistics are categorical."),
            ("Unique values", "Per-column counts and frequencies exclude missing values."),
            ("Dated headers", "CSV Record is the one-based record position in the headerless PC_Builds file. Date markers are kept as source text."),
        ], columns=["Metric", "Definition"]).to_excel(
            writer, sheet_name="Definitions", index=False
        )

        for sheet in writer.sheets.values():
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions
            for column in sheet.columns:
                for cell in column:
                    if cell.data_type in {"f", "e"}:
                        cell.data_type = "s"
                width = max(len(str(cell.value)) for cell in column if cell.value is not None)
                sheet.column_dimensions[column[0].column_letter].width = min(width + 3, 80)

    print("\n" + "=" * 60)
    print("Excel data quality report generated successfully!")
    print(f"Location: {output_path}")
    print("=" * 60)


# Main execution
def main():

    print("SiliconScope - Data Profiling Pipeline")

    datasets = load_datasets()

    for name, df in datasets.items():
        print_summary(name, df)

    export_excel_report(datasets)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--comprehensive", action="store_true")
    if parser.parse_args().comprehensive:
        from profilers.report import run

        raise SystemExit(run(ROOT_DIR))
    main()

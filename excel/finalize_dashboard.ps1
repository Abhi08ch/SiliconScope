param([Parameter(Mandatory=$true)][string]$WorkbookPath,
      [Parameter(Mandatory=$true)][string]$StatusPath)
$ErrorActionPreference = "Stop"
$Excel = $null
$Book = $null
$status = [ordered]@{ desktop_calculated=$false; pivot_table=$false; pivot_chart=$false; slicer=$false; warnings=@() }
try {
    $Excel = New-Object -ComObject Excel.Application
    if ($Excel.Workbooks.Count -ne 0) { throw "Excel already has open workbooks in this automation instance." }
    $Excel.Visible = $false
    $Excel.DisplayAlerts = $false
    $Excel.ScreenUpdating = $false
    $status.excel_version = $Excel.Version
    $Book = $Excel.Workbooks.Open($WorkbookPath, 0, $false)
    if ($Book.ReadOnly) { throw "Excel opened the staged workbook read-only." }
    try {
        $PivotSheet = $Book.Worksheets.Add([Type]::Missing, $Book.Worksheets.Item("Data Coverage"))
        $PivotSheet.Name = "Native GPU Pivot"
        $PivotSheet.Range("A1:H2").Merge()
        $PivotSheet.Range("A1").Value2 = "GPU listing coverage | native PivotTable"
        $PivotSheet.Range("A1").Font.Size = 18
        $PivotSheet.Range("A3:H3").Merge()
        $PivotSheet.Range("A3").Value2 = "HardwareDeals | additive counts only | slice by chipset"
        $PivotSheet.Activate()
        $Excel.ActiveWindow.DisplayGridlines = $false
        $PivotSheet.Range("A:H").ColumnWidth = 16
        $cache = $Book.PivotCaches().Create(1, "tblGPUCohorts", 6)
        $pivot = $cache.CreatePivotTable($PivotSheet.Range("A6"), "GPUListingCoverage")
        $pivot.PivotFields("marketplace").Orientation = 1
        $pivot.PivotFields("product_condition").Orientation = 2
        $field = $pivot.AddDataField($pivot.PivotFields("observations"), "Listing observations", -4157)
        $field.NumberFormat = "#,##0"
        $pivot.TableStyle2 = "PivotStyleMedium9"
        $status.pivot_table = $true
        try {
            $chart = $PivotSheet.ChartObjects().Add(325, 90, 480, 300).Chart
            $chart.SetSourceData($pivot.TableRange1)
            $chart.ChartType = 51
            $chart.HasTitle = $true
            $chart.ChartTitle.Text = "Listing observations by condition"
            if ($chart.PivotLayout -and $chart.PivotLayout.PivotTable) {
                $status.pivot_chart = $true
            } else {
                $chart.Parent.Delete()
                $status.warnings += "Excel did not attach the chart to the native PivotTable."
            }
        } catch {
            $status.warnings += "Native PivotChart creation failed (HRESULT $($_.Exception.HResult))."
        }
        try {
            $slicerCache = $Book.SlicerCaches.Add2($pivot, "chipset")
            $null = $slicerCache.Slicers.Add($PivotSheet, [Type]::Missing, "GPUChipset", "Chipset", 90, 830, 145, 285)
            $status.slicer = ($slicerCache.Slicers.Count -gt 0)
        } catch {
            $status.warnings += "Native slicer creation failed (HRESULT $($_.Exception.HResult))."
        }
    } catch {
        $status.warnings += "Native PivotTable setup failed (HRESULT $($_.Exception.HResult))."
    }
    $Book.Worksheets.Item("Executive Dashboard").Activate()
    $Excel.CalculateFullRebuild()
    try {
        $preview = Join-Path (Split-Path $StatusPath -Parent) "executive-preview.png"
        $status.chart_rendered = $Book.Worksheets.Item("Executive Dashboard").ChartObjects(1).Chart.Export($preview, "PNG")
        if ($status.chart_rendered) { $status.chart_preview_bytes = (Get-Item -LiteralPath $preview).Length }
    } catch {
        $status.warnings += "Excel chart raster preview was unavailable."
    }
    $Book.Save()
    $status.desktop_calculated = $true
} catch {
    $status.warnings += "Desktop automation failed (HRESULT $($_.Exception.HResult))."
} finally {
    if ($Book) {
        $Book.Close($false)
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($Book)
    }
    if ($Excel) {
        if ($Excel.Workbooks.Count -eq 0) { $Excel.Quit() }
        [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($Excel)
    }
    $status | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8 -LiteralPath $StatusPath
}

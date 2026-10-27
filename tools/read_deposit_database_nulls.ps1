param([Parameter(Mandatory=$true)][string]$RunDirectory)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$OutputEncoding=[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$dnRun=[IO.Path]::GetFullPath($RunDirectory)
$dnAllowed=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../runs/deposit-models'))+[IO.Path]::DirectorySeparatorChar
if (-not $dnRun.StartsWith($dnAllowed,[StringComparison]::OrdinalIgnoreCase)) { throw 'Readback run outside project model copies' }
$dnProfile=Get-Content -LiteralPath (Join-Path $dnRun 'input/profile.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$dnDatabase=Join-Path $dnRun 'database/deposit.mdb'
$dnConnection=New-Object System.Data.OleDb.OleDbConnection('Provider=Microsoft.ACE.OLEDB.12.0;Data Source="'+$dnDatabase+'";Mode=Read;')
$dnOutput=[ordered]@{reader='ADO OleDb IsDBNull/IS NULL, Mode=Read';null_source_lines=[ordered]@{}}
try {
    $dnConnection.Open()
    foreach ($dnProperty in $dnProfile.spec.element_units.PSObject.Properties) {
        $dnField=$dnProperty.Name
        if ($dnField -notmatch '^[a-z][a-z0-9_]{0,17}$') { throw 'Unexpected element field' }
        $dnCommand=$dnConnection.CreateCommand()
        $dnCommand.CommandText='SELECT [source_line] FROM [assay] WHERE ['+$dnField+'] IS NULL ORDER BY [source_line]'
        $dnReader=$dnCommand.ExecuteReader()
        $dnLines=[Collections.Generic.List[int]]::new()
        while ($dnReader.Read()) { [void]$dnLines.Add([int]$dnReader.GetValue(0)) }
        $dnReader.Dispose()
        $dnCommand.Dispose()
        $dnOutput.null_source_lines[$dnField]=$dnLines.ToArray()
    }
} finally {
    $dnConnection.Dispose()
}
$dnText=$dnOutput | ConvertTo-Json -Depth 6 -Compress
[IO.File]::WriteAllText((Join-Path $dnRun 'database-null-readback.json'),$dnText,[Text.UTF8Encoding]::new($false))
$dnCounts=[ordered]@{}
foreach ($dnField in $dnOutput.null_source_lines.Keys) { $dnCounts[$dnField]=@($dnOutput.null_source_lines[$dnField]).Count }
$dnCounts | ConvertTo-Json -Compress

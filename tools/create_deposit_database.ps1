param([Parameter(Mandatory=$true)][string]$RunDirectory)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)

$fwRun = [IO.Path]::GetFullPath($RunDirectory)
$fwAllowed = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../runs')) + [IO.Path]::DirectorySeparatorChar
if (-not $fwRun.StartsWith($fwAllowed, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Run directory outside project runs'
}

$inputPath = Join-Path $fwRun 'database_input.json'
if (-not (Test-Path -LiteralPath $inputPath)) {
    throw 'database_input.json not found in run directory'
}

$fwInput = Get-Content -LiteralPath $inputPath -Raw -Encoding UTF8 | ConvertFrom-Json

$dbRel = if ($fwInput.PSObject.Properties['database_rel_path'] -and $fwInput.database_rel_path) {
    $fwInput.database_rel_path
} else {
    'database/deposit.mdb'
}

$fwDatabase = [IO.Path]::GetFullPath((Join-Path $fwRun $dbRel))
$fwRunPrefix = $fwRun.TrimEnd([IO.Path]::DirectorySeparatorChar) + [IO.Path]::DirectorySeparatorChar
if (-not $fwDatabase.StartsWith($fwRunPrefix, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'Database output resolves outside the owned run'
}
$dbDir = [System.IO.Path]::GetDirectoryName($fwDatabase)
if (-not (Test-Path -LiteralPath $dbDir)) {
    [void][System.IO.Directory]::CreateDirectory($dbDir)
}

if (Test-Path -LiteralPath $fwDatabase) {
    throw 'Database already exists; reconcile, do not replay'
}

$fwCreateConnection = 'Provider=Microsoft.ACE.OLEDB.12.0;Data Source="' + $fwDatabase + '";Jet OLEDB:Engine Type=5;'
$fwCatalog = New-Object -ComObject ADOX.Catalog
try {
    [void]$fwCatalog.Create($fwCreateConnection)
    [void]$fwCatalog.ActiveConnection.Close()
} finally {
    [void][Runtime.InteropServices.Marshal]::ReleaseComObject($fwCatalog)
}

$fwReadConnection = 'Provider=Microsoft.ACE.OLEDB.12.0;Data Source="' + $fwDatabase + '";'
$fwConnection = New-Object System.Data.OleDb.OleDbConnection($fwReadConnection)
$fwTransaction = $null
try {
    $fwConnection.Open()
    foreach ($fwTable in $fwInput.tables) {
        $fwCommand = $fwConnection.CreateCommand()
        $fwCommand.CommandText = $fwTable.ddl
        [void]$fwCommand.ExecuteNonQuery()
        $fwCommand.Dispose()
    }
    $fwTransaction = $fwConnection.BeginTransaction()
    foreach ($fwTable in $fwInput.tables) {
        $fwCommand = $fwConnection.CreateCommand()
        $fwCommand.Transaction = $fwTransaction
        $fwNames = @($fwTable.columns | ForEach-Object { '[' + $_.name + ']' })
        $fwPlaceholders = @($fwNames | ForEach-Object { '?' })
        $fwCommand.CommandText = 'INSERT INTO ['+$fwTable.name+'] ('+($fwNames -join ',')+') VALUES ('+($fwPlaceholders -join ',')+')'
        foreach ($fwColumn in $fwTable.columns) {
            $fwType = switch ($fwColumn.kind) {
                'double' { [System.Data.OleDb.OleDbType]::Double }
                'integer' { [System.Data.OleDb.OleDbType]::Integer }
                'text' { [System.Data.OleDb.OleDbType]::VarWChar }
                default { throw ('Unknown declared parameter type: ' + $fwColumn.kind) }
            }
            $fwParameter = $fwCommand.Parameters.Add($fwColumn.name, $fwType)
            if ($fwColumn.kind -eq 'text') { $fwParameter.Size = [int]$fwColumn.width }
        }
        foreach ($fwRow in $fwTable.rows) {
            for ($fwIndex=0; $fwIndex -lt $fwTable.columns.Count; $fwIndex++) {
                $fwValue = [string]$fwRow[$fwIndex]
                $fwKind = $fwTable.columns[$fwIndex].kind
                $fwCommand.Parameters[$fwIndex].Value = if ($fwValue -eq '' -or $null -eq $fwValue) { [DBNull]::Value }
                    elseif ($fwKind -eq 'double') { [double]::Parse($fwValue, [Globalization.CultureInfo]::InvariantCulture) }
                    elseif ($fwKind -eq 'integer') { [int]::Parse($fwValue, [Globalization.CultureInfo]::InvariantCulture) }
                    else { $fwValue }
            }
            if ($fwCommand.ExecuteNonQuery() -ne 1) { throw 'Insert did not affect exactly one row' }
        }
        $fwCommand.Dispose()
    }
    $fwTransaction.Commit()
    $fwTransaction.Dispose()
    $fwTransaction = $null
    $fwCounts = [ordered]@{}
    foreach ($fwTable in $fwInput.tables) {
        $fwCommand = $fwConnection.CreateCommand()
        $fwCommand.CommandText = 'SELECT COUNT(*) FROM ['+$fwTable.name+']'
        $fwCounts[$fwTable.name] = [int]$fwCommand.ExecuteScalar()
        $fwCommand.Dispose()
        if ($fwCounts[$fwTable.name] -ne $fwTable.rows.Count) { throw 'Readback count differs from staged rows' }
    }
    $fwCounts | ConvertTo-Json -Compress
} catch {
    if ($null -ne $fwTransaction) { $fwTransaction.Rollback() }
    throw
} finally {
    $fwConnection.Dispose()
}

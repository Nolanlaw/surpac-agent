# Generic New-Deposit Surpac 2020 driver.
# Cooperative cancellation at stage boundaries; preserves completed outputs.
set workflowDir [file normalize [file dirname [info script]]]
set receiptFile [file join $workflowDir native_receipt.tsv]

if {[file exists $receiptFile]} {
    error "Native receipt already exists; reconcile, do not replay"
}

set receipt [open $receiptFile {WRONLY CREAT EXCL}]
fconfigure $receipt -encoding utf-8 -translation lf

proc record {key value} {
    global receipt
    puts $receipt "$key\t$value"
    flush $receipt
}

proc checkpoint {stage} {
    global workflowDir
    record stage $stage
    if {[file exists [file join $workflowDir cancel.request]]} {
        error CANCELLED_BY_OWNER
    }
}

proc csvrow {stream values} {
    set encoded {}
    foreach value $values {
        lappend encoded "\"[string map [list \" \"\"] $value]\""
    }
    puts $stream [join $encoded ,]
}

proc exportTable {db directory table columns} {
    set stream [open [file join $directory "native_${table}.csv"] {WRONLY CREAT EXCL}]
    fconfigure $stream -encoding utf-8 -translation lf
    csvrow $stream $columns
    $db SclQuery query $table
    foreach column $columns {$query SclQueryColumn $column}
    $query SclProcess
    $query SclGetIterator iterator
    set count 0
    while {[$iterator SclIterateNext row] == $::SCL_TRUE} {
        set values {}
        foreach column $columns {lappend values [$row SclGetValueByName $column]}
        csvrow $stream $values
        incr count
    }
    close $stream
    SclDestroy query
    return $count
}

proc exportMesh {area filename} {
    set stream [open $filename {WRONLY CREAT EXCL}]
    fconfigure $stream -encoding utf-8 -translation lf
    csvrow $stream {object_id trisolation_id triangle_id x0 y0 z0 x1 y1 z1 x2 y2 z2}
    $area SclGetTriobjects objects
    $objects SclIterateFirst oi
    while {[$oi SclIterateNext object] == $::SCL_TRUE} {
        $object SclIterateFirst ti
        while {[$ti SclIterateNext solid] == $::SCL_TRUE} {
            $solid SclIterateFirst fi
            while {[$fi SclIterateNext face] == $::SCL_TRUE} {
                set row [list [$object SclGetId] [$solid SclGetId] [$face SclGetId]]
                foreach v {v0 v1 v2} {
                    $face SclGetValueByName $v point
                    foreach axis {x y z} {lappend row [$point SclGetValueByName $axis]}
                }
                csvrow $stream $row
            }
        }
    }
    close $stream
}

proc inspectSolids {area prefix} {
    $area SclGetTriobjects objects
    $objects SclIterateFirst oi
    while {[$oi SclIterateNext object] == $::SCL_TRUE} {
        $object SclIterateFirst ti
        while {[$ti SclIterateNext solid] == $::SCL_TRUE} {
            set key "${prefix}_[$solid SclGetId]"
            record "${key}_closure" [$solid SclGetValueByName closure]
            record "${key}_native_volume" [$solid SclGetValueByName volume]
        }
    }
}

proc exportBlocks {filename} {
    set bm [SclBlockModelGetCurrentModel]
    SclBlockModelGetAttributes $bm names types
    set stream [open $filename {WRONLY CREAT EXCL}]
    fconfigure $stream -encoding utf-8 -translation lf
    csvrow $stream [concat block_index $names]
    set iterator [SclBlockModelIterateStart $bm $names]
    set count 0
    while {1} {
        set index [SclBlockModelIterateNext $iterator values]
        if {$index == -1} {break}
        csvrow $stream [concat $index $values]
        incr count
    }
    SclBlockModelIterateEnd $iterator
    close $stream
    return $count
}

record state started
record surpac_version [SclLicenseManager getVersion]

set code [catch {
    checkpoint database_open
    cd $workflowDir
    SclFunction "GEOLOGY DATABASE DISCONNECT" {}
    set ddbPath [file join $workflowDir database deposit.ddb]
    SclOpenDatabase db $ddbPath "GeologyDatabase"

    source [file join $workflowDir database_schema.tcl]
    foreach {table columns} $databaseTables {
        checkpoint "database_$table"
        record "rows_$table" [exportTable $db $workflowDir $table $columns]
    }

    # Desurvey trajectory verification
    if {[file exists [file join $workflowDir trajectory_requests.tsv]]} {
        checkpoint database_trajectory
        set requests [open [file join $workflowDir trajectory_requests.tsv] r]
        set trajStream [open [file join $workflowDir trajectory.csv] {WRONLY CREAT EXCL}]
        fconfigure $trajStream -encoding utf-8 -translation lf
        csvrow $trajStream {hole_id depth x y z azimuth dip}
        set count 0
        while {[gets $requests line] >= 0} {
            if {[string trim $line] == ""} continue
            lassign [split $line "\t"] hole depth
            $db SclDrillholeXYZ $hole $depth x y z azimuth dip
            csvrow $trajStream [list $hole $depth $x $y $z $azimuth $dip]
            incr count
        }
        close $requests
        close $trajStream
        record trajectory_points $count
    }

    SclDestroy db
    SclFunction "GEOLOGY DATABASE DISCONNECT" {}
    checkpoint database_completed

    # Solids step
    checkpoint solid_creating
    SclCreateSwa swa "Deposit Mesh Solid"
    source [file join $workflowDir geometry.tcl]
    $swa SclSwaSaveDtmFile ore.str "binary=on"
    SclCreateSwa reopened "Reopened Solid"
    $reopened SclSwaOpenFile ore.dtm
    exportMesh $reopened [file join $workflowDir triangles.csv]
    inspectSolids $reopened "deposit_solid"
    SclDestroy reopened
    SclDestroy swa
    checkpoint solid_completed

    # Block model step
    checkpoint model_creating
    source [file join $workflowDir create.tcl]

    checkpoint estimating
    source [file join $workflowDir estimate.tcl]

    checkpoint exporting
    record exported_blocks [exportBlocks [file join $workflowDir blocks.csv]]
    SclFunction "BM EXIT" {}

    checkpoint model_reread
    set status [SclFunction "BLOCK MODEL OPEN" {frm00906={{modname="model.mdl" use_const="N"}}}]
    if {$status != 0} {error "Native model reread failed: $status"}
    record reread_blocks [exportBlocks [file join $workflowDir blocks_reread.csv]]
    SclFunction "BM EXIT" {}
    checkpoint completed

    record state completed
} message]

if {$code} {
    if {$message == "CANCELLED_BY_OWNER"} {
        record state cancelled
    } else {
        record state failed
    }
    record error $message
    record trace $errorInfo
}
close $receipt
exit $code

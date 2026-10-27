# Verification in a fresh owned process; source files are copies.
SclPause 2
set out [open native_reopen_receipt.tsv {WRONLY CREAT EXCL}]
fconfigure $out -encoding utf-8 -translation lf
puts $out "pid\t[pid]"
set previousPlotEditor [SclSystemOption get plot_editor]
set code [catch {
    foreach name {section_world_points section_projected_intervals section_envelope_slices} {
        SclCreateSwa swa check_$name
        $swa SclSwaOpenFile ${name}.str
        $swa SclSwaSaveStringFile ${name}_readback.str "binary=off|header=Companion_section_readback,,Verification_copy"
        puts $out "${name}\tloaded_and_exported"
        flush $out
    }
    SclSystemOption set plot_editor surpac
    set result [SclFunction "PLOT PREVIEW" {}]
    puts $out "plot_preview_status\t$result"
    set result [SclFunction "RECALL PLOT" {
        frm00620={
            {
                _action=apply
                _pause=0
                plot_file_name="section_h_h.dwf"
                append_option="replace"
            }
        }
    }]
    puts $out "dwf_recall_status\t$result"
    if {$result != $::SCL_OK} {error "Native DWF recall failed"}
    puts $out "state\tdwf_recalled_for_visual_check"
} message]
if {$code != 0} {
    puts $out "state\tfailed"
    puts $out "error\t$message"
}
if {[catch {SclSystemOption set plot_editor $previousPlotEditor} restoreMessage]} {
    puts $out "plot_editor_restore_error\t$restoreMessage"
} else {
    puts $out "plot_editor_after\t[SclSystemOption get plot_editor]"
}
close $out

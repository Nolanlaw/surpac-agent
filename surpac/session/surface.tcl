# Fixed native terrain workflow; no public script or file prefix argument.
# All work is in one Python-reserved command directory. Source layers remain.
namespace eval ::surpac_dispatch {
    proc surface_export_triangles {objects path} {
        set stream [open $path {WRONLY CREAT EXCL}]
        fconfigure $stream -encoding utf-8 -translation lf
        set count 0
        set code [catch {
            puts $stream "object_id,trisolation_id,triangle_id,x0,y0,z0,x1,y1,z1,x2,y2,z2"
            $objects SclIterateFirst oi
            while {[$oi SclIterateNext object] == $::SCL_TRUE} {
                $object SclIterateFirst ti
                while {[$ti SclIterateNext surface] == $::SCL_TRUE} {
                    $surface SclIterateFirst fi
                    while {[$fi SclIterateNext face] == $::SCL_TRUE} {
                        incr count
                        if {$count > 20000} {error "Terrain triangle limit exceeded"}
                        set row [list [$object SclGetId] [$surface SclGetId] [$face SclGetId]]
                        foreach v {v0 v1 v2} {
                            $face SclGetValueByName $v point
                            foreach axis {x y z} {lappend row [$point SclGetValueByName $axis]}
                        }
                        puts $stream [join $row ,]
                    }
                }
            }
        } message]
        close $stream
        if {$code != 0} {error $message}
        if {$count == 0} {error "Reopened terrain contains no triangles"}
        return $count
    }

    proc build_terrain {args_name} {
        upvar $args_name args
        foreach key {directory layer breaklines check_distance_m make_contours} {
            if {![info exists args($key)]} {error "Missing terrain parameter $key"}
        }
        set directory [file normalize $args(directory)]
        set parent [file split [file normalize [file join $::sc_project runs surpac-session]]]
        set parts [file split $directory]
        if {![string equal -nocase $parent [lrange $parts 0 [expr {[llength $parent]-1}]]]} {
            error "Terrain output is outside the bound session directory"
        }
        if {![file isdirectory $directory] || ![file isfile [file join $directory surface.str]]} {
            error "Reserved terrain input is missing"
        }
        if {$args(breaklines) ni {Y N} || $args(make_contours) ni {Y N}} {
            error "Terrain switches must be explicit Y/N"
        }
        if {![string is double -strict $args(check_distance_m)] || $args(check_distance_m) < 0.0005 || $args(check_distance_m) > 0.02} {
            error "Common point check distance outside native bounds"
        }
        set layer $args(layer)
        if {![regexp {^sc_t_[a-f0-9]{12}$} $layer]} {error "Invalid generated terrain layer identity"}
        if {[SclSwaExists $layer] == $::SCL_TRUE} {error "Terrain layer already exists; reconcile command"}
        foreach name {surface.dtm triangles.csv contours.str} {
            if {[file exists [file join $directory $name]]} {error "Terrain output already exists; reconcile command"}
        }
        set previous_cwd [pwd]
        set code [catch {
            cd $directory
            # Current2020 form176, explicitly XY, no clipping or interpolated points.
            set form [format {
                frm00126={{
                    _action="apply"
                    location="surface.str"
                    object_num="1"
                    obj_name="Agent terrain"
                    output_fname=""
                    plane="xy"
                    activate_plane="N"
                    break="%s"
                    anyspots="N"
                    brktest="Y"
                    check_distance="%.12g"
                    interpolate_new_points="N"
                    apply_boundary="N"
                }}
            } $args(breaklines) $args(check_distance_m)]
            set native_status [SclFunction "CREATE DTM" $form]
            if {$native_status != $::SCL_OK} {error "Native CREATE DTM returned $native_status"}
            if {![file isfile surface.dtm]} {error "Native CREATE DTM did not produce surface.dtm"}
            SclCreateSwa swa $layer
            $swa SclSwaOpenFile [file join $directory surface.dtm]
            $swa SclGetTriobjects objects
            set triangles [surface_export_triangles $objects [file join $directory triangles.csv]]
            $objects SclDraw "style=HGS_color=face=green,HGS_color=edge=green,HGS_face_pattern=solid"
            set vp [SclViewport getActive]
            $vp SclSetActiveLayer $swa
            $vp SclSetValueByName visibility $swa on
            $vp SclSetValueByName facevisibility $swa on
            $vp SclSetValueByName edgevisibility $swa on
            set contours_created 0
            if {$args(make_contours) eq "Y"} {
                foreach key {min_z max_z interval_m} {
                    if {![info exists args($key)] || ![string is double -strict $args($key)]} {
                        error "Missing finite contour parameter $key"
                    }
                }
                set form [format {
                    frm04949={{
                        _action="apply"
                        indloc=""
                        dtmfld="Z"
                        cloc="contours"
                        conrng="%.12g,%.12g,%.12g"
                        index="N"
                        dtmloc="surface"
                        ci="%.12g"
                        annloc=""
                        deftype="I"
                        ptrange=""
                        conmin="%.12g"
                        trisolation_id="1"
                        conmax="%.12g"
                        valind=""
                        object_id="1"
                        contval="N"
                    }}
                    frm00121=table { _action } {{ "apply" } { "apply" } { "apply" }}
                } $args(min_z) $args(max_z) $args(interval_m) $args(interval_m) $args(min_z) $args(max_z)]
                set native_status [SclFunction "EXTRACT CONTOUR" $form]
                if {$native_status != $::SCL_OK} {error "Native EXTRACT CONTOUR returned $native_status"}
                if {[file isfile contours.str]} {
                    set contour_layer "${layer}_contours"
                    if {[SclSwaExists $contour_layer] == $::SCL_TRUE} {error "Contour layer already exists"}
                    SclCreateSwa contours_swa $contour_layer
                    $contours_swa SclSwaOpenFile [file join $directory contours.str]
                    $contours_swa SclSwaSaveStringFile [file join $directory contours.str] "binary=off"
                    $contours_swa SclGetStrings contour_strings
                    $contour_strings SclDraw "style=HGS_color=line=orange"
                    $vp SclSetValueByName visibility $contours_swa on
                    set contours_created 1
                }
            }
            set output [format {"layer":%s,"triangles":%d,"native_reopen_verified":true,"contours_created":%s} \
                [json_escape_string $layer] $triangles [expr {$contours_created ? "true" : "false"}]]
            set output "\{$output\}"
        } message]
        cd $previous_cwd
        if {$code != 0} {error $message}
        return [list $layer $triangles $output]
    }
}

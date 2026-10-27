# surpac/session/dispatch.tcl
# Native Surpac 2020 SCL dispatcher for session interaction.
# Sourced per request via [source dispatch.tcl]. No persistent global state assumed.

namespace eval ::surpac_dispatch {
    variable SCL_TRUE
    variable SCL_FALSE
    variable SCL_OK
    variable SCL_ERROR

    if {![info exists ::SCL_TRUE]} { set ::SCL_TRUE 1 }
    if {![info exists ::SCL_FALSE]} { set ::SCL_FALSE 0 }
    if {![info exists ::SCL_OK]} { set ::SCL_OK 0 }
    if {![info exists ::SCL_ERROR]} { set ::SCL_ERROR 1 }

    # Decode UTF-8 hex argument exactly once
    proc decode_hex {raw_hex} {
        if {[string length $raw_hex] % 2 != 0 || ![regexp {^[0-9a-fA-F]*$} $raw_hex]} {
            error "Invalid UTF-8 hexadecimal argument"
        }
        return [encoding convertfrom utf-8 [binary format H* $raw_hex]]
    }

    # Robust JSON string escaping
    proc json_escape_string {val} {
        set res ""
        set len [string length $val]
        for {set i 0} {$i < $len} {incr i} {
            set c [string index $val $i]
            scan $c %c code
            if {$c eq "\""} {
                append res "\\\""
            } elseif {$c eq "\\"} {
                append res "\\\\"
            } elseif {$c eq "\b"} {
                append res "\\b"
            } elseif {$c eq "\f"} {
                append res "\\f"
            } elseif {$c eq "\n"} {
                append res "\\n"
            } elseif {$c eq "\r"} {
                append res "\\r"
            } elseif {$c eq "\t"} {
                append res "\\t"
            } elseif {$code < 32} {
                append res [format "\\u%04x" $code]
            } else {
                append res $c
            }
        }
        return "\"$res\""
    }

    proc json_string_list {items} {
        set quoted [list]
        foreach item $items {
            lappend quoted [json_escape_string $item]
        }
        return "\[[join $quoted {, }]\]"
    }

    proc finite_number {value} {
        if {![string is double -strict $value] || [catch {expr {abs(double($value)) < Inf}} valid] || !$valid} {
            error "Expected a finite numeric viewport value"
        }
        return [expr {double($value)}]
    }

    proc viewport_state {vp} {
        SclViewport getCameraPosition $vp cx cy cz
        SclViewport getTargetPosition $vp tx ty tz
        SclViewport getCameraUpVector $vp ux uy uz
        SclViewport getExtents $vp xmin xmax ymin ymax zmin zmax
        SclViewport getViewScale $vp sx sy sz
        set projection [$vp SclGetValueByName projection]
        set rotation [$vp SclGetValueByName rotationincrement]
        foreach name {cx cy cz tx ty tz ux uy uz xmin xmax ymin ymax zmin zmax sx sy sz rotation} {
            set $name [finite_number [set $name]]
        }
        # Orthographic zoom can change while every field above stays equal.
        # Read the actual viewport-plane mapping; it is not a surface intersection.
        SclViewport getpixelsize $vp px py
        set px [finite_number $px]; set py [finite_number $py]
        if {$px <= 0 || $py <= 0} {error "Native viewport pixel dimensions must be positive"}
        set mapping {}
        foreach {key vx vy} {center 0 0 left -1 0 right 1 0 bottom 0 -1 top 0 1} {
            SclViewport viewToWorld $vp $vx $vy wx wy wz
            foreach axis {x y z} value [list $wx $wy $wz] {
                set plane($key,$axis) [finite_number $value]
            }
            lappend mapping [format {"%s": [%.17g, %.17g, %.17g]} $key \
                $plane($key,x) $plane($key,y) $plane($key,z)]
        }
        set width2 0.; set height2 0.
        foreach axis {x y z} {
            set dx [expr {$plane(right,$axis)-$plane(left,$axis)}]
            set dy [expr {$plane(top,$axis)-$plane(bottom,$axis)}]
            set width2 [expr {$width2+$dx*$dx}]
            set height2 [expr {$height2+$dy*$dy}]
        }
        set width [finite_number [expr {sqrt($width2)}]]
        set height [finite_number [expr {sqrt($height2)}]]
        if {$width <= 0 || $height <= 0} {error "Native viewport-plane mapping has no area"}
        set framing [format {%s, "world_width": %.17g, "world_height": %.17g, "world_units_per_pixel": [%.17g, %.17g], "coordinate_reference": "SCL_VIEW_TO_WORLD_PLANE", "surface_intersection": false} \
            [join $mapping ", "] $width $height [expr {$width/$px}] [expr {$height/$py}]]
        return [format {"camera": [%.17g, %.17g, %.17g], "target": [%.17g, %.17g, %.17g], "up_vector": [%.17g, %.17g, %.17g], "extents": {"xmin": %.17g, "xmax": %.17g, "ymin": %.17g, "ymax": %.17g, "zmin": %.17g, "zmax": %.17g}, "view_scale": [%.17g, %.17g, %.17g], "projection": %s, "rotation_degrees": %.17g, "pixel_size": [%.17g, %.17g], "framing": {%s}} \
            $cx $cy $cz $tx $ty $tz $ux $uy $uz $xmin $xmax $ymin $ymax $zmin $zmax $sx $sy $sz [json_escape_string $projection] $rotation $px $py $framing]
    }

    proc extra_descriptions {point} {
        set values [list]
        # desc is the documented whole point description. Read only its actual
        # field extent, retaining a bounded fallback if this getter is absent.
        set count 100
        set description_fields [list]
        set have_whole_description 0
        if {![catch {set description [$point SclGetValueByName desc]}]} {
            set description_fields [split $description ","]
            set have_whole_description 1
            set count [llength $description_fields]
            if {$count > 100} {set count 100}
        }
        for {set index 4} {$index <= $count} {incr index} {
            set key "d$index"
            set value ""
            # Surpac 2020 preserves the 100th subfield in desc/STR, but this
            # build's named d100 getter raises an empty error. Use the observed
            # documented whole-description field, never drop a source column.
            if {[catch {set value [$point SclGetValueByName $key]}] && $have_whole_description} {
                set value [lindex $description_fields [expr {$index - 1}]]
            }
            if {$value ne ""} {lappend values $key $value}
        }
        return $values
    }

    proc format_point {sid seg pt x y z d1 d2 d3 {extra {}}} {
        if {![string is double -strict $x]} { set x 0.0 }
        if {![string is double -strict $y]} { set y 0.0 }
        if {![string is double -strict $z]} { set z 0.0 }
        if {![string is integer -strict $sid]} { set sid 0 }
        if {![string is integer -strict $seg]} { set seg 0 }
        if {![string is integer -strict $pt]} { set pt 0 }
        set x_val [expr {double($x)}]
        set y_val [expr {double($y)}]
        set z_val [expr {double($z)}]
        set parts [list \
            "\"string_id\": [expr {int($sid)}]" \
            "\"segment_index\": [expr {int($seg)}]" \
            "\"point_index\": [expr {int($pt)}]" \
            "\"x\": $x_val" \
            "\"y\": $y_val" \
            "\"z\": $z_val" \
            "\"d1\": [json_escape_string $d1]" \
            "\"d2\": [json_escape_string $d2]" \
            "\"d3\": [json_escape_string $d3]" \
        ]
        foreach {key value} $extra {
            lappend parts "[json_escape_string $key]: [json_escape_string $value]"
        }
        return "{[join $parts {, }]}"
    }

    proc get_visible_graphics_layers {} {
        set layers [list]
        if {[info commands sclGraphicsLayers] ne ""} {
            catch {
                sclGraphicsLayers SclIterateFirst it
                while {[$it SclIterateNext swa] == $::SCL_TRUE} {
                    set lname ""
                    catch { set lname [$swa SclGetId] }
                    if {$lname ne ""} {
                        lappend layers $lname
                    }
                }
            }
        }
        return $layers
    }

    proc get_all_swas {} {
        set swas [list]
        if {[info commands sclSwas] ne ""} {
            catch {
                sclSwas SclIterateFirst it
                while {[$it SclIterateNext swa] == $::SCL_TRUE} {
                    set sname ""
                    catch { set sname [$swa SclGetId] }
                    if {$sname ne ""} {
                        lappend swas $sname
                    }
                }
            }
        }
        return $swas
    }

    proc extract_geometry {swa_handle} {
        set geom_list [list]
        set pt_count 0
        set seg_count 0
        set str_count 0

        set strings_handle ""
        set res ""
        catch { set res [$swa_handle SclGetStrings strings_handle] }
        if {$strings_handle eq "" && $res ne "" && $res ne "0"} {
            set strings_handle $res
        }
        if {$strings_handle ne ""} {
            set si_code [catch { $strings_handle SclIterateFirst si }]
            if {$si_code == 0} {
                while {[$si SclIterateNext string] == $::SCL_TRUE} {
                    incr str_count
                    set sid 0
                    catch { set sid [$string SclGetId] }
                    set gi_code [catch { $string SclIterateFirst gi }]
                    if {$gi_code == 0} {
                        set seg_idx 0
                        while {[$gi SclIterateNext segment] == $::SCL_TRUE} {
                            incr seg_count
                            set pi_code [catch { $segment SclIterateFirst pi }]
                            if {$pi_code == 0} {
                                set pt_idx 0
                                while {[$pi SclIterateNext point] == $::SCL_TRUE} {
                                    incr pt_count
                                    if {$pt_count > 200000} {error "Geometry exceeds the session point limit"}
                                    set x [$point SclGetValueByName x]
                                    set y [$point SclGetValueByName y]
                                    set z [$point SclGetValueByName z]
                                    set d1 ""; set d2 ""; set d3 ""
                                    catch { set d1 [$point SclGetValueByName d1] }
                                    catch { set d2 [$point SclGetValueByName d2] }
                                    catch { set d3 [$point SclGetValueByName d3] }
                                    lappend geom_list [format_point $sid $seg_idx $pt_idx $x $y $z $d1 $d2 $d3 [extra_descriptions $point]]
                                    incr pt_idx
                                }
                            }
                            incr seg_idx
                        }
                    }
                }
            }
        }
        set counts "{\"points\": $pt_count, \"segments\": $seg_count, \"strings\": $str_count}"
        set geom_json "\[[join $geom_list {, }]\]"
        return [list $counts $geom_json $pt_count $seg_count $str_count]
    }

    proc write_receipt_atomic {path json_text} {
        set dir [file dirname $path]
        if {$dir ne "" && ![file exists $dir]} {
            file mkdir $dir
        }
        # Keep the atomic temporary name short in the same directory. Appending
        # to a long receipt name can exceed this Tcl/Windows build's path limit.
        set tmp [file join $dir ".r[pid]_[clock clicks].tmp"]
        set fp [open $tmp w]
        fconfigure $fp -encoding utf-8 -translation lf
        puts -nonewline $fp $json_text
        close $fp
        file rename -force $tmp $path
    }

    proc build_receipt {status action layer layers cwd pid tcl_ver counts geom outputs err} {
        set parts [list]
        lappend parts "\"schema\": \"surpac-session-receipt/v1\""
        lappend parts "\"status\": [json_escape_string $status]"
        lappend parts "\"action\": [json_escape_string $action]"
        lappend parts "\"layer\": [json_escape_string $layer]"
        lappend parts "\"layers\": [json_string_list $layers]"
        lappend parts "\"cwd\": [json_escape_string $cwd]"
        lappend parts "\"pid\": [expr {int($pid)}]"
        lappend parts "\"tcl_version\": [json_escape_string $tcl_ver]"
        lappend parts "\"counts\": $counts"
        lappend parts "\"geometry\": $geom"
        lappend parts "\"outputs\": $outputs"
        if {$err eq "" || $err eq "null"} {
            lappend parts "\"error\": null"
        } else {
            lappend parts "\"error\": [json_escape_string $err]"
        }
        return "{\n  [join $parts ",\n  "]\n}\n"
    }

    proc execute {action receipt_path args_array_name} {
        upvar $args_array_name args

        set status "OK"
        set err_msg ""
        set target_layer ""
        set known_layers [get_visible_graphics_layers]
        if {[llength $known_layers] == 0} {
            set known_layers [get_all_swas]
        }
        set counts "{\"points\": 0, \"segments\": 0, \"strings\": 0}"
        set geom "\[\]"
        set outputs "{}"
        set cwd [pwd]
        set proc_pid [pid]
        set tcl_ver [info patchlevel]

        set exec_code [catch {
            switch -exact -- $action {
                "state" {
                    # Query active layer, viewport camera/target, visible layers
                    set vp ""
                    catch { set vp [SclViewport getActive] }
                    if {$vp eq "" && [info commands SclGetActiveViewport] ne ""} {
                        catch { SclGetActiveViewport vp }
                    }
                    if {$vp ne ""} {
                        catch {
                            set activeArea ""
                            set res ""
                            catch { set res [$vp SclGetActiveLayer activeArea] }
                            if {$activeArea eq "" && $res ne "" && $res ne "0"} {
                                set activeArea $res
                            }
                            if {$activeArea ne ""} {
                                set target_layer [$activeArea SclGetId]
                            }
                        }
                    }
                    set cam_x 0.0; set cam_y 0.0; set cam_z 0.0
                    set tgt_x 0.0; set tgt_y 0.0; set tgt_z 0.0
                    if {$vp ne ""} {
                        catch {
                            SclViewport getCameraPosition $vp cx cy cz
                            set cam_x [expr {double($cx)}]
                            set cam_y [expr {double($cy)}]
                            set cam_z [expr {double($cz)}]
                            SclViewport getTargetPosition $vp tx ty tz
                            set tgt_x [expr {double($tx)}]
                            set tgt_y [expr {double($ty)}]
                            set tgt_z [expr {double($tz)}]
                        }
                    }
                    set current_model ""
                    if {[info commands SclBlockModelGetCurrentModel] ne ""} {
                        catch { set current_model [SclBlockModelGetCurrentModel] }
                    }
                    set all_swas [get_all_swas]
                    set vis_layers [get_visible_graphics_layers]
                    if {[llength $vis_layers] > 0} {
                        set known_layers $vis_layers
                    }
                    set counts [format "{\"graphics_layers\": %d, \"swas\": %d, \"points\": 0, \"segments\": 0, \"strings\": 0}" \
                        [llength $vis_layers] [llength $all_swas]]
                    set outputs [format "{\"active_layer\": %s, \"graphics_layers\": %s, \"swas\": %s, \"camera\": \[%f, %f, %f\], \"target\": \[%f, %f, %f\], \"current_model\": %s}" \
                        [json_escape_string $target_layer] \
                        [json_string_list $vis_layers] \
                        [json_string_list $all_swas] \
                        $cam_x $cam_y $cam_z $tgt_x $tgt_y $tgt_z \
                        [json_escape_string $current_model]]
                }

                "inspect_string" {
                    # Frozen argument: layer
                    if {![info exists args(layer)] || $args(layer) eq ""} {
                        error "Missing required argument 'layer' for inspect_string"
                    }
                    set target_layer $args(layer)
                    if {[info commands SclSwaExists] ne ""} {
                        if {[SclSwaExists $target_layer] != $::SCL_TRUE} {
                            error "Layer '$target_layer' does not exist"
                        }
                    }
                    SclCreateSwa swa $target_layer
                    set ext [extract_geometry $swa]
                    set counts [lindex $ext 0]
                    set geom [lindex $ext 1]
                    set pt_count [lindex $ext 2]
                    set seg_count [lindex $ext 3]
                    set str_count [lindex $ext 4]
                    set outputs [format "{\"layer\": %s, \"point_count\": %d, \"segment_count\": %d, \"string_count\": %d}" \
                        [json_escape_string $target_layer] $pt_count $seg_count $str_count]
                }

                "create_string" {
                    # Frozen arguments: layer, input_path (or path)
                    if {![info exists args(layer)] || $args(layer) eq ""} {
                        error "Missing required argument 'layer' for create_string"
                    }
                    set target_layer $args(layer)
                    set in_path ""
                    if {[info exists args(input_path)] && $args(input_path) ne ""} {
                        set in_path $args(input_path)
                    } elseif {[info exists args(path)] && $args(path) ne ""} {
                        set in_path $args(path)
                    } else {
                        error "Missing required argument 'input_path' for create_string"
                    }
                    if {![file exists $in_path]} {
                        error "Input file does not exist: $in_path"
                    }
                    if {[info commands SclSwaExists] ne ""} {
                        if {[SclSwaExists $target_layer] == $::SCL_TRUE} {
                            error "Layer '$target_layer' already exists"
                        }
                    }
                    SclCreateSwa swa $target_layer
                    $swa SclSwaOpenFile $in_path
                    catch {
                        set vp [SclViewport getActive]
                        if {$vp ne ""} {
                            $vp SclSetActiveLayer $swa
                        }
                    }
                    catch {
                        $swa SclGetStrings strings
                        $strings SclDraw
                    }
                    set ext [extract_geometry $swa]
                    set counts [lindex $ext 0]
                    set geom [lindex $ext 1]
                    set outputs [format "{\"layer\": %s, \"input_path\": %s, \"loaded\": true}" \
                        [json_escape_string $target_layer] [json_escape_string $in_path]]
                    # Update known layers
                    if {[lsearch -exact $known_layers $target_layer] == -1} {
                        lappend known_layers $target_layer
                    }
                }

                "create_mesh" {
                    foreach key {layer input_path export_path} {
                        if {![info exists args($key)] || $args($key) eq ""} { error "Missing mesh argument $key" }
                    }
                    set target_layer $args(layer)
                    if {[SclSwaExists $target_layer] == $::SCL_TRUE} { error "Mesh layer already exists" }
                    SclCreateSwa swa $target_layer
                    $swa SclSwaOpenFile $args(input_path)
                    $swa SclGetTriobjects objects
                    $objects SclDraw "style=HGS_color=face=green,HGS_color=edge=green,HGS_face_pattern=solid"
                    set vp [SclViewport getActive]
                    $vp SclSetActiveLayer $swa
                    $vp SclSetValueByName visibility $swa on
                    $vp SclSetValueByName facevisibility $swa on
                    $vp SclSetValueByName edgevisibility $swa on
                    set stream [open $args(export_path) {WRONLY CREAT EXCL}]
                    fconfigure $stream -encoding utf-8 -translation lf
                    set count 0
                    set mesh_code [catch {
                        puts $stream "object_id,trisolation_id,triangle_id,x0,y0,z0,x1,y1,z1,x2,y2,z2"
                        $objects SclIterateFirst oi
                        while {[$oi SclIterateNext object] == $::SCL_TRUE} {
                            $object SclIterateFirst ti
                            while {[$ti SclIterateNext solid] == $::SCL_TRUE} {
                                $solid SclIterateFirst fi
                                while {[$fi SclIterateNext face] == $::SCL_TRUE} {
                                    incr count
                                    if {$count > 200000} {error "Mesh triangle limit exceeded"}
                                    set row [list [$object SclGetId] [$solid SclGetId] [$face SclGetId]]
                                    foreach v {v0 v1 v2} {
                                        $face SclGetValueByName $v point
                                        foreach axis {x y z} {lappend row [$point SclGetValueByName $axis]}
                                    }
                                    puts $stream [join $row ,]
                                }
                            }
                        }
                    } mesh_error]
                    close $stream
                    if {$mesh_code != 0} {error $mesh_error}
                    if {$count == 0} {error "The loaded mesh contains no triangles"}
                    set counts "{\"triangles\": $count}"
                    set outputs [format "{\"layer\":%s,\"triangles\":%d,\"export_path\":%s}" \
                        [json_escape_string $target_layer] $count [json_escape_string $args(export_path)]]
                }

                "build_surface" {
                    source [file join $::sc_project surpac session surface.tcl]
                    set surface_result [build_terrain args]
                    set target_layer [lindex $surface_result 0]
                    set counts "{\"triangles\": [lindex $surface_result 1]}"
                    set outputs [lindex $surface_result 2]
                    if {[lsearch -exact $known_layers $target_layer] == -1} {
                        lappend known_layers $target_layer
                    }
                }

                "export_string" {
                    # Frozen arguments: layer, output_path (or path)
                    if {![info exists args(layer)] || $args(layer) eq ""} {
                        error "Missing required argument 'layer' for export_string"
                    }
                    set target_layer $args(layer)
                    set out_path ""
                    if {[info exists args(output_path)] && $args(output_path) ne ""} {
                        set out_path $args(output_path)
                    } elseif {[info exists args(path)] && $args(path) ne ""} {
                        set out_path $args(path)
                    } else {
                        error "Missing required argument 'output_path' for export_string"
                    }
                    if {[info commands SclSwaExists] ne ""} {
                        if {[SclSwaExists $target_layer] != $::SCL_TRUE} {
                            error "Layer '$target_layer' does not exist"
                        }
                    }
                    SclCreateSwa swa $target_layer
                    $swa SclSwaSaveStringFile $out_path "binary=off"
                    set ext [extract_geometry $swa]
                    set counts [lindex $ext 0]
                    set geom [lindex $ext 1]
                    set outputs [format "{\"layer\": %s, \"output_path\": %s, \"saved\": true}" \
                        [json_escape_string $target_layer] [json_escape_string $out_path]]
                }

                "capture_view" {
                    if {![info exists args(output_path)] || $args(output_path) eq ""} {
                        error "Missing capture output_path"
                    }
                    set image_path [file normalize $args(output_path)]
                    set evidence_parts [file split [file normalize [file join $::sc_project runs surpac-session]]]
                    set image_parts [file split $image_path]
                    if {![string equal -nocase $evidence_parts [lrange $image_parts 0 [expr {[llength $evidence_parts]-1}]]]
                            || [file tail $image_path] ne "viewport.png"} {
                        error "Capture output must be the reserved viewport.png in native session evidence"
                    }
                    if {[file exists $image_path]} {error "Capture image already exists; overwrite refused"}
                    set image_directory [file dirname $image_path]
                    if {![file isdirectory $image_directory]} {error "Capture directory was not reserved"}
                    set vp [SclViewport getActive]
                    set camera_before [viewport_state $vp]
                    set previous_directory [pwd]
                    # Fixed native parameters avoid interpolating any project
                    # path or Agent text into Surpac's form grammar.
                    set capture_code [catch {
                        cd $image_directory
                        set form {frm00321={{
                            _action="apply" _pause="0" _error="abort" _missing="cancel"
                            filename="viewport" file_type="png" copy_type="viewport"
                        }}}
                        set native_status [SclFunction "GIF DUMP" $form]
                        if {$native_status != $::SCL_OK} {error "Native GIF DUMP returned $native_status"}
                    } capture_error]
                    set restore_code [catch {cd $previous_directory} restore_error]
                    if {$restore_code != 0} {error "Capture could not restore its native working directory: $restore_error"}
                    if {$capture_code != 0} {error $capture_error}
                    if {![file isfile $image_path]} {error "Native GIF DUMP returned without its PNG"}
                    set camera_after [viewport_state $vp]
                    set outputs [format {{"image_path": %s, "source": "SURPAC_NATIVE_GIF_DUMP", "camera_before": {%s}, "camera_after": {%s}, "working_directory_restored": true}} \
                        [json_escape_string $image_path] $camera_before $camera_after]
                }

                "display" {
                    # Frozen arguments: layer, visibility, facevisibility, edgevisibility (or operation)
                    if {![info exists args(layer)] || $args(layer) eq ""} {
                        error "Missing required argument 'layer' for display"
                    }
                    set target_layer $args(layer)
                    if {[info commands SclSwaExists] ne ""} {
                        if {[SclSwaExists $target_layer] != $::SCL_TRUE} {
                            error "Layer '$target_layer' does not exist"
                        }
                    }
                    SclCreateSwa swa $target_layer
                    set vp ""
                    catch { set vp [SclViewport getActive] }
                    if {$vp eq ""} {
                        error "No active viewport available for display command"
                    }
                    if {[info exists args(make_active)] && $args(make_active)} {
                        $vp SclSetActiveLayer $swa
                    }
                    if {[info exists args(operation)]} {
                        switch -exact -- [string tolower $args(operation)] {
                            "show" { $vp SclSetValueByName visibility $swa on }
                            "hide" { $vp SclSetValueByName visibility $swa off }
                            "wireframe" {
                                $vp SclSetValueByName facevisibility $swa off
                                $vp SclSetValueByName edgevisibility $swa on
                            }
                            "solid" {
                                $vp SclSetValueByName facevisibility $swa on
                                $vp SclSetValueByName edgevisibility $swa on
                            }
                            "faces_only" {
                                $vp SclSetValueByName facevisibility $swa on
                                $vp SclSetValueByName edgevisibility $swa off
                            }
                            default {
                                error "Unsupported display operation '$args(operation)'. Supported: show, hide, wireframe, solid, faces_only"
                            }
                        }
                    }
                    if {[info exists args(visibility)]} {
                        $vp SclSetValueByName visibility $swa $args(visibility)
                    }
                    if {[info exists args(facevisibility)]} {
                        $vp SclSetValueByName facevisibility $swa $args(facevisibility)
                    }
                    if {[info exists args(edgevisibility)]} {
                        $vp SclSetValueByName edgevisibility $swa $args(edgevisibility)
                    }
                    set visual_role "unchanged"
                    if {[info exists args(role)]} {
                        set visual_role $args(role)
                        switch -exact -- $visual_role {
                            reference { set line_color white; set face_color green }
                            candidate { set line_color cyan; set face_color cyan }
                            drillholes { set line_color yellow; set face_color yellow }
                            ore { set line_color green; set face_color green }
                            default { error "Unsupported visual role" }
                        }
                        $swa SclGetStrings role_strings
                        $role_strings SclDraw "style=ssi_method=line,HGS_color=line=$line_color"
                        $swa SclGetTriobjects role_objects
                        if {[$role_objects SclCountItems] > 0} {
                            $role_objects SclDraw "style=HGS_color=face=$face_color,HGS_color=edge=$line_color,HGS_face_pattern=solid"
                        }
                    }
                    set cur_vis ""
                    set cur_face ""
                    set cur_edge ""
                    catch { set cur_vis [$vp SclGetValueByName visibility $swa] }
                    catch { set cur_face [$vp SclGetValueByName facevisibility $swa] }
                    catch { set cur_edge [$vp SclGetValueByName edgevisibility $swa] }
                    set outputs [format "{\"layer\": %s, \"visibility\": %s, \"facevisibility\": %s, \"edgevisibility\": %s, \"role\": %s}" \
                        [json_escape_string $target_layer] \
                        [json_escape_string $cur_vis] \
                        [json_escape_string $cur_face] \
                        [json_escape_string $cur_edge] [json_escape_string $visual_role]]
                }

                "camera" {
                    # Frozen arguments: getter + documented orbit action (e.g. operation)
                    set vp ""
                    catch { set vp [SclViewport getActive] }
                    if {$vp eq ""} {
                        error "No active viewport available for camera command"
                    }
                    set op ""
                    if {[info exists args(operation)]} {
                        set op $args(operation)
                    } elseif {[info exists args(action)]} {
                        set op $args(action)
                    }
                    set before [viewport_state $vp]
                    foreach key {camera_x camera_y camera_z target_x target_y target_z up_x up_y up_z rotationincrement} {
                        if {[info exists args($key)]} {finite_number $args($key)}
                    }
                    if {[info exists args(projection)] && $args(projection) ni {orthographic perspective}} {
                        error "Projection must be orthographic or perspective"
                    }
                    if {$op eq "set_frame"} {
                        foreach key {camera_x camera_y camera_z target_x target_y target_z up_x up_y up_z} {
                            if {![info exists args($key)]} {error "set_frame requires camera, target and up vectors"}
                        }
                        set dx [expr {$args(target_x)-$args(camera_x)}]
                        set dy [expr {$args(target_y)-$args(camera_y)}]
                        set dz [expr {$args(target_z)-$args(camera_z)}]
                        set crossx [expr {$dy*$args(up_z)-$dz*$args(up_y)}]
                        set crossy [expr {$dz*$args(up_x)-$dx*$args(up_z)}]
                        set crossz [expr {$dx*$args(up_y)-$dy*$args(up_x)}]
                        if {$crossx == 0 && $crossy == 0 && $crossz == 0} {
                            error "Camera direction and up vector must be nonzero and nonparallel"
                        }
                    }
                    if {[info exists args(rotationincrement)]} {
                        if {$args(rotationincrement) <= 0 || $args(rotationincrement) > 360} {error "Rotation increment must be in (0,360] degrees"}
                        $vp SclSetValueByName rotationincrement $args(rotationincrement)
                    }
                    if {[info exists args(projection)]} {$vp SclSetValueByName projection $args(projection)}
                    set executed_op $op
                    switch -exact -- [string tolower $op] {
                        "" - "get" - "getter" {
                            set executed_op "get"
                        }
                        "zoomall" - "zoom_all" {
                            SclViewport zoomAll $vp
                            set executed_op "zoomAll"
                        }
                        "zoomin" - "zoom_in" {
                            SclViewport zoomIn $vp
                            set executed_op "zoomIn"
                        }
                        "zoomout" - "zoom_out" {
                            SclViewport zoomOut $vp
                            set executed_op "zoomOut"
                        }
                        "orbitup" - "orbit_up" {
                            SclViewport orbitUp $vp
                            set executed_op "orbitUp"
                        }
                        "orbitdown" - "orbit_down" {
                            SclViewport orbitDown $vp
                            set executed_op "orbitDown"
                        }
                        "orbitleft" - "orbit_left" {
                            SclViewport orbitLeft $vp
                            set executed_op "orbitLeft"
                        }
                        "orbitright" - "orbit_right" {
                            SclViewport orbitRight $vp
                            set executed_op "orbitRight"
                        }
                        "plan" {
                            SclViewport plan $vp
                            set executed_op "plan"
                        }
                        "section" {
                            SclViewport section $vp
                            set executed_op "section"
                        }
                        "longsection" - "long_section" {
                            SclViewport longSection $vp
                            set executed_op "longSection"
                        }
                        "rollleft" - "roll_left" {
                            SclViewport rollLeft $vp
                            set executed_op "rollLeft"
                        }
                        "rollright" - "roll_right" {
                            SclViewport rollRight $vp
                            set executed_op "rollRight"
                        }
                        "resetview" - "reset_view" {
                            SclViewport resetView $vp
                            set executed_op "resetView"
                        }
                        "configure" {
                            set executed_op "configure"
                        }
                        "set_frame" {
                            SclViewport setTargetPosition $vp $args(target_x) $args(target_y) $args(target_z)
                            SclViewport setCameraPosition $vp $args(camera_x) $args(camera_y) $args(camera_z)
                            SclViewport setCameraUpVector $vp $args(up_x) $args(up_y) $args(up_z)
                            set executed_op "set_frame"
                        }
                        default {
                            set status "UNSUPPORTED"
                            error "Camera operation '$op' is unproven/unsupported. Supported: zoomAll, zoomIn, zoomOut, orbitUp, orbitDown, orbitLeft, orbitRight, plan, section, longSection, rollLeft, rollRight, resetView, get"
                        }
                    }
                    set outputs [format "{\"operation\": %s, \"before\": {%s}, %s}" \
                        [json_escape_string $executed_op] $before [viewport_state $vp]]
                }

                "pick_segment" {
                    set prompt "Select a point on the segment (Esc to cancel)"
                    set select_result [
                        SclSelectPoint ptHandle $prompt selLayer selString selSeg selPt selX selY selZ selDesc
                    ]
                    if {$select_result == $::SCL_OK} {
                        if {![info exists selString] || $selString < 1 || ![info exists ptHandle]} {
                            error "The selected entity has no supported String/Segment/Point identity"
                        }
                        set target_layer $selLayer
                        set d1 [$ptHandle SclGetValueByName d1]
                        set d2 [$ptHandle SclGetValueByName d2]
                        set d3 [$ptHandle SclGetValueByName d3]
                        set pt_geom [format_point $selString $selSeg $selPt $selX $selY $selZ $d1 $d2 $d3 [extra_descriptions $ptHandle]]
                        set geom "\[$pt_geom\]"
                        set counts "{\"points\": 1, \"segments\": 1, \"strings\": 1}"
                        set outputs [format "{\"native_return_code\": %d, \"layer\": %s, \"string_id\": %d, \"segment_index\": %d, \"point_index\": %d, \"x\": %f, \"y\": %f, \"z\": %f, \"point_description\": %s}" \
                            $select_result \
                            [json_escape_string $selLayer] \
                            [expr {int($selString)}] \
                            [expr {int($selSeg)}] \
                            [expr {int($selPt)}] \
                            [expr {double($selX)}] \
                            [expr {double($selY)}] \
                            [expr {double($selZ)}] \
                            [json_escape_string $selDesc]]
                    } else {
                        set status "ENDED_WITHOUT_SELECTION"
                        set err_msg "Native selection ended without a point; Esc and other native end causes are not distinguished"
                        set counts "{\"points\": 0, \"segments\": 0, \"strings\": 0}"
                        set geom "\[\]"
                        set outputs "{\"native_return_code\": $select_result}"
                    }
                }

                default {
                    set status "UNSUPPORTED"
                    error "Action '$action' is unproven/unsupported. Supported actions: state, inspect_string, create_string, export_string, display, camera, pick_segment."
                }
            }
        } caught_error]

        if {$exec_code != 0} {
            if {$status eq "OK"} {
                set status "ERROR"
            }
            set err_msg $caught_error
        }

        set receipt_json [build_receipt $status $action $target_layer $known_layers $cwd $proc_pid $tcl_ver $counts $geom $outputs $err_msg]

        if {$receipt_path ne ""} {
            write_receipt_atomic $receipt_path $receipt_json
        }

        return $receipt_json
    }
}

# Entry point when sourced
set ::sc_current_action "state"
if {[info exists ::sc_action] && $::sc_action ne ""} {
    set ::sc_current_action $::sc_action
}

set ::sc_current_receipt ""
if {[info exists ::sc_receipt] && $::sc_receipt ne ""} {
    set ::sc_current_receipt $::sc_receipt
}

catch {array unset ::sc_decoded_args}
array set ::sc_decoded_args {}
if {[info exists ::sc_arg]} {
    foreach ::sc_k [array names ::sc_arg] {
        set ::sc_decoded_args($::sc_k) [::surpac_dispatch::decode_hex $::sc_arg($::sc_k)]
    }
}

::surpac_dispatch::execute $::sc_current_action $::sc_current_receipt ::sc_decoded_args

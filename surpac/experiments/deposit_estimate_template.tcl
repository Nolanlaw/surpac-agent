set status [ SclFunction "BM FILL INVERSE DISTANCE" {
  frm20511={
    {
      weightByField="N"
      datasrc="STRING FILE"
      location="points1.str"
      id="1"
      range="1"
      constrain="N"
      atts={
        {
          data_src_type="STRING FILE"
          att="grade"
          field="1"
          attribute=null
          dist_att="nearest"
          true_dist_att=""
          avgdist_att="avgdist"
          true_avgdist_att=""
          numsam_att="n_samples"
          numdrillhole_att="n_holes"
          classification_att=""
          classification_value=""
        }
      }
    }
  }
  frm20080={
    {
      search="ELLIPSOID"
      minsamples="@MINIMUM@"
      maxsamples="@MAXIMUM@"
      majordist="@RADIUS@"
      vertdist="999"
      const_by_id="Y"
      desc_field="D2"
      max_samp_per_id="@PERHOLE@"
      resolution="@CELL@, @CELL@, @CELL@"
      axis_1="0"
      axis_2="0"
      axis_3="0"
      semimajfact="1"
      minorfact="1"
      string_file_source="true"
      storeNumberOfDrillHoles="true"
      rotationTypes="Surpac ZXY LRL"
      first_axis_rotation="L"
      sec_axis_rotation="R"
      third_axis_rotation="L"
      sec_axis="X"
      third_axis="Y"
      majorbrg=""
      dip=""
      tilt=""
      showAdv="N"
      gradeDistTable={
        {
          gradeFrom=""
          gradeTo=""
          distance=""
        }
      }
    }
  }
  frm20102={
    {
      power="@POWER@"
      outfile="idw1"
      report_format=".not - Surpac Note File"
      dpt0="1"
      dpt1="1"
      dpt2="1"
      debug="No"
      constrain="Yes"
    }
  }
  frm20111={
    {
      constraints=table { not op contype location id extension rnga rngb lbound ubound ext } {
        { "" "INSIDE" "3DM" "ore.dtm" "" "" "1" "1" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
        { "" "" "" "" "" "" "" "" "" "" "" }
      }
      conexp=""
      confile=""
      keep_blocks="Y"
    }
  }
  frm00121={
    {
      _action=""
    }
  }
}]


if {$status != 0} {error "Native estimator failed: $status"}


set status [SclFunction "PARTIAL PERCENTAGES" {
  constraint_type="3DM" attribute="ore_fraction" precision="3"
  save="Y" save_file_name="partial.bpp" file="ore.dtm" id="1" inside="Y" object_range="1" trisol_range="1"
  frm00121={{_action=""}}
}]
if {$status != 0} {error "Native partial fractions failed: $status"}
set bm [SclBlockModelGetCurrentModel]
set iterator [SclBlockModelIterateStart $bm {grade n_holes}]
set rejected 0
while {1} {
    set index [SclBlockModelIterateNext $iterator values]
    if {$index == -1} {break}
    lassign $values grade holes
    if {$grade != -99 && $holes < @MINHOLES@} {
        set status [SclBlockModelSetValues $bm $index {grade} {-99}]
        if {$status != 0} {error "Eligibility mask failed"}
        incr rejected
    }
}
SclBlockModelIterateEnd $iterator
record grade_insufficient_holes_masked $rejected
set status [SclFunction "BM SAVE MODEL" {frm00121={{_action=""}}}]
if {$status != 0} {error "Native model save failed"}

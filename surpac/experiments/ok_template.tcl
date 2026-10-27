# Forms adapted from the installed official Surpac 2020 tutorial
# block_modelling/_05c_ordinary_kriging.tcl; values replaced by the preparer.
# Surpac c1 is PARTIAL sill; co is nugget. No variogram file is silently fitted.
set status [ SclFunction "BM FILL OK" {
  frm20030={{attname="\u91d1\u54c1\u4f4d"}}
  frm20601={{
    dist_att="\u6700\u8fd1\u8ddd\u79bb"
    avgdist_att="\u5e73\u5747\u8ddd\u79bb"
    numsam_att="\u6837\u54c1\u6570\u91cf"
    kgvar_att="p3_kriging_variance"
    negative_weights_att="p3_negative_weights"
  }}
  frm20040={{
    datasrc="STRING FILE"
    location="points.str"
    id="1"
    range="1"
    field="1"
    constrain="N"
  }}
  frm20080={{
    search="ELLIPSOID"
    minsamples="3"
    maxsamples="15"
    majordist="200"
    vertdist="999"
    const_by_id="Y"
    desc_field="D2"
    max_samp_per_id="3"
    resolution="10, 10, 5"
    axis_1="0"
    axis_2="0"
    axis_3="0"
    semimajfact="@RATIO@"
    minorfact="@RATIO@"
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
  }}
  frm20101={{
    vg_model_file_name=""
    model="SPHERICAL"
    co="@NUGGET@"
    c1="@PARTIAL_SILL@"
    a1="@RANGE@"
    azimuth1="0"
    plunge1="0"
    dip1="0"
    semi_ratio1="@RATIO@"
    minor_ratio1="@RATIO@"
    dpt0="1"
    dpt1="1"
    dpt2="1"
    outfile="ok_parameters"
    report_format=".not - Surpac Note File"
    debug="N"
    constrain="Y"
  }}
  frm20111={{
    constraints=table { not op contype location id extension rnga rngb lbound ubound ext } {
      { "" "INSIDE" "3DM" "ore.dtm" "" "" "@DOMAIN@" "@DOMAIN@" "" "" "" }
    }
    conexp=""
    confile=""
    keep_blocks="N"
  }}
  frm00121={{_action=""}}
}]

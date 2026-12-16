# Surpac Agent

Copyright (c) 2026 Hongyu Wan. The original project code and documentation are licensed under the [Apache License 2.0](LICENSE).

GEOVIA Surpac is a commercial product and trademark of Dassault Systèmes. Surpac Agent is an independent integration and is neither affiliated with nor endorsed by Dassault Systèmes.

## Engineering responsibility and disclaimer

THIS SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS
FOR A PARTICULAR PURPOSE, AND NONINFRINGEMENT.

Engineering outputs, geological models, resource estimates, survey adjustments, and
draft blasting proposals produced with this software are technical aids only and DO
NOT constitute statutory or professional approval. Final resource declarations,
geotechnical sign-offs, and field blasting authorizations remain the sole
responsibility of qualified, licensed professionals (e.g., Competent Persons / QPs
and licensed blasting engineers) in accordance with applicable regulations and
reporting codes (such as JORC and GB/T 17766).

## Third-party notices

Surpac Agent integrates with GEOVIA Surpac, which is a separate product of Dassault Systèmes. The source repository and installation bundle do not contain Surpac, its licence, or its official manual.

The installation bundle includes a separate CPython runtime and third-party Python packages. Their licence files and package metadata are retained in the bundle under `runtime/Lib/site-packages/`; Python is distributed by the Python Software Foundation.

The surface-envelope calculation uses Shapely 2.1.2 and GEOS. The installed wheel retains the Shapely, GEOS and Windows dependency licence texts in `runtime/Lib/site-packages/shapely-2.1.2.dist-info/licenses/`. These dependencies are included in the private runtime, not installed globally.

The optional survey adapter invokes a separately obtained GNU Gama2.31 executable as an external process. GNU Gama is GPL software and is not redistributed in this repository or bundle. Its official download, exact validated executable digest and source link are documented in `docs/SURVEY_ADJUSTMENT.md`.

The maintainer's offline bundle may include the optional isolated-GUI provider with Microsoft winappCli v0.7.1 and its SkiaSharp and HarfBuzz native dependencies. Their source, hashes, and licence texts are retained under `tools/vendor/winapp/`. The GitHub native-interface bundle omits those executables; native SCL, Java accessibility and WPF semantic controls do not require them. The source repository contains the notices and provenance, but not these executable binaries. The bundle manifest lists the files actually supplied.

The example drillhole and geometry tables in `examples/` and `templates/` are synthetic or empty fixtures. They are not mine measurements.

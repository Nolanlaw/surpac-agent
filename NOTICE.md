# Third-party notices

Surpac Agent integrates with GEOVIA Surpac, which is a separate product of Dassault Systèmes. The source repository and installation bundle do not contain Surpac, its licence, or its official manual.

The installation bundle includes a separate CPython runtime and third-party Python packages. Their licence files and package metadata are retained in the bundle under `runtime/Lib/site-packages/`; Python is distributed by the Python Software Foundation.

The surface-envelope calculation uses Shapely 2.1.2 and GEOS. The installed wheel retains the Shapely, GEOS and Windows dependency licence texts in `runtime/Lib/site-packages/shapely-2.1.2.dist-info/licenses/`. These dependencies are included in the private runtime, not installed globally.

The optional survey adapter invokes a separately obtained GNU Gama2.31 executable as an external process. GNU Gama is GPL software and is not redistributed in this repository or bundle. Its official download, exact validated executable digest and source link are documented in `docs/SURVEY_ADJUSTMENT.md`.

The maintainer's offline bundle may include the optional isolated-GUI provider with Microsoft winappCli v0.7.1 and its SkiaSharp and HarfBuzz native dependencies. Their source, hashes, and licence texts are retained under `tools/vendor/winapp/`. The GitHub native-interface bundle omits those executables; native SCL, Java accessibility and WPF semantic controls do not require them. The source repository contains the notices and provenance, but not these executable binaries. The bundle manifest lists the files actually supplied.

The example drillhole and geometry tables in `examples/` and `templates/` are synthetic or empty fixtures. They are not mine measurements.

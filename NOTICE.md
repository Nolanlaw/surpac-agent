# Third-party notices

Surpac Agent integrates with GEOVIA Surpac, which is a separate product of Dassault Systèmes. The source repository and installation bundle do not contain Surpac, its licence, or its official manual.

The installation bundle includes a separate CPython runtime and third-party Python packages. Their licence files and package metadata are retained in the bundle under `runtime/Lib/site-packages/`; Python is distributed by the Python Software Foundation.

The optional isolated-GUI provider in the installation bundle contains Microsoft winappCli v0.7.1 and its SkiaSharp and HarfBuzz native dependencies. Their source, hashes, and licence texts are retained under `tools/vendor/winapp/`. The source repository contains the notices and provenance, but not these executable binaries.

The example drillhole and geometry tables in `examples/` and `templates/` are synthetic or empty fixtures. They are not mine measurements.

# Third-party notices

This project is independent and is not affiliated with, sponsored by, or endorsed by Tecan.
FluentControl, Tecan, and related names are trademarks of their respective owners.
No Tecan software, DLLs, worktable data, carrier templates, audit logs, or other vendor assets
are distributed in this repository.

## pyTecanFluent

- Repository: <https://github.com/leylabmpi/pyTecanFluent>
- License: MIT
- Copyright: Copyright (c) 2017, Nick Youngblut
- The worklist dialect and some labware-handling semantics in `servers/fluent-mcp/core/`
  draw on the pyTecanFluent reference implementation and its sample worklists.
  The MIT license text is included at `licenses/pyTecanFluent-MIT.txt`.

## Python

The control kit uses only the Python standard library. No third-party Python packages are
vendored or required by the bridge or the NL-to-worklist generator.

## Three.js r170 and OrbitControls

Copyright © 2010-2024 three.js authors. Distributed under the MIT License.

- [Three.js r170](https://github.com/mrdoob/three.js/tree/r170) and [OrbitControls](https://github.com/mrdoob/three.js/blob/r170/examples/jsm/controls/OrbitControls.js)
- The offline viewer uses local, minified ES modules, including the matrix and dashed-line exports used for joint motion, in `sandbox/vendor/`. Unused exports were removed.
- The full [MIT notice and permission terms](licenses/three-MIT.txt) are also embedded in `three.module.js` for standalone copies.

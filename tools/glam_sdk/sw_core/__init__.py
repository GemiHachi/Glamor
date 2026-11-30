"""Vendored core SolidWorks Python COM automation primitives (MIT License)."""

import os

# Never trigger automatic pip installs at runtime inside Glamor / Portable bundles.
os.environ.setdefault("SW_AUTO_INSTALL_DEPENDENCIES", "off")

#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
Helpers for course notebooks: make sure a recent Node.js is available,
and display a page served by the notebook's VM inside the notebook.

Usage:

    from classroom_extensions.colab_setup import ensure_node, show_page

    ensure_node(22, 13)
    show_page("/index.html", port=3000, height=360)
"""

import re
import shutil
import subprocess
from typing import Optional, Tuple

from .node_install import install_from_nodesource
from .util import is_colab

__all__ = ["ensure_node", "show_page"]

Version = Tuple[int, int, int]


def _parse_node_version(raw: Optional[str]) -> Optional[Version]:
    """Extract (major, minor, patch) from the output of ``node --version``."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", raw or "")
    if not match:
        return None
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def _read_installed_node_version() -> Optional[str]:
    """Return the raw output of ``node --version``, or None if Node.js is absent."""
    node_bin = shutil.which("node")
    if not node_bin:
        return None
    try:
        return subprocess.check_output([node_bin, "--version"], text=True).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def _is_node_compatible(version: Optional[Version], min_major: int, min_minor: int) -> bool:
    """True if ``version`` is at least ``min_major.min_minor``."""
    if version is None:
        return False
    return (version[0], version[1]) >= (min_major, min_minor)


def ensure_node(min_major: int = 22, min_minor: int = 13) -> Version:
    """
    Make sure Node.js >= ``min_major.min_minor`` is installed.

    Nothing is installed when the VM already has a compatible version.
    Otherwise, on Google Colab, Node.js ``min_major`` is installed from
    NodeSource, with the same steps as the ``%install_nodejs`` magic.

    Args:
        min_major: the minimum major version
        min_minor: the minimum minor version within ``min_major``

    Returns:
        The installed version, as (major, minor, patch)

    Raises:
        RuntimeError: if no compatible version is available afterwards,
            or if one is missing outside Google Colab
    """
    raw = _read_installed_node_version()
    version = _parse_node_version(raw)
    if _is_node_compatible(version, min_major, min_minor):
        print(f"Node.js {raw} is available (>= {min_major}.{min_minor}).")
        return version

    if not is_colab():
        raise RuntimeError(
            f"Node.js >= {min_major}.{min_minor} is required "
            f"(found: {raw or 'none'}). Install it, then run this cell again."
        )

    print(f"Node.js found: {raw or 'none'}. Installing Node.js {min_major}...")
    install_from_nodesource(min_major)

    raw = _read_installed_node_version()
    version = _parse_node_version(raw)
    if not _is_node_compatible(version, min_major, min_minor):
        raise RuntimeError(
            f"Node.js >= {min_major}.{min_minor} could not be installed "
            f"(found: {raw or 'none'})."
        )
    print(f"Node.js {raw} is ready.")
    return version


def show_page(url_path: str = "/", port: int = 3000, height: int = 450) -> None:
    """
    Display a page served on ``port`` by the notebook's VM.

    On Google Colab, the page is shown in an iframe in the cell output.
    Elsewhere, its local URL is printed.

    Args:
        url_path: the path of the page, for example ``/index.html``
        port: the port of the server running on the VM
        height: the height of the iframe, in pixels

    Returns:
        None
    """
    path = url_path if url_path.startswith("/") else f"/{url_path}"
    if is_colab():
        # pylint: disable=import-outside-toplevel,import-error,no-name-in-module
        from google.colab import output

        output.serve_kernel_port_as_iframe(int(port), path=path, height=int(height))
    else:
        print(f"Page: http://localhost:{int(port)}{path}")

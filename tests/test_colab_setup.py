#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""Tests for classroom_extensions.colab_setup"""

# pylint: disable=protected-access

import sys
import types
import unittest
from unittest.mock import MagicMock, patch

from classroom_extensions import colab_setup
from classroom_extensions.colab_setup import ensure_node, show_page

MODULE = "classroom_extensions.colab_setup"


class TestVersions(unittest.TestCase):
    """Parsing and comparing Node.js versions"""

    def test_parse(self):
        """Versions are read from node --version"""
        self.assertEqual(colab_setup._parse_node_version("v22.22.1"), (22, 22, 1))
        self.assertIsNone(colab_setup._parse_node_version("unknown"))
        self.assertIsNone(colab_setup._parse_node_version(None))

    def test_compare(self):
        """Only major.minor matters"""
        compatible = colab_setup._is_node_compatible
        self.assertTrue(compatible((22, 13, 0), 22, 13))
        self.assertTrue(compatible((24, 0, 0), 22, 13))
        self.assertFalse(compatible((22, 12, 9), 22, 13))
        self.assertFalse(compatible((20, 18, 0), 22, 13))
        self.assertFalse(compatible(None, 22, 13))


class TestEnsureNode(unittest.TestCase):
    """Conditional installation of Node.js"""

    def test_nothing_installed_when_compatible(self):
        """A compatible Node.js is left alone"""
        with patch(f"{MODULE}._read_installed_node_version", return_value="v22.22.1"), patch(
            f"{MODULE}.install_from_nodesource"
        ) as install:
            self.assertEqual(ensure_node(22, 13), (22, 22, 1))
            install.assert_not_called()

    def test_installs_on_colab_when_too_old(self):
        """An old Node.js is upgraded on Colab"""
        with patch(f"{MODULE}.is_colab", return_value=True), patch(
            f"{MODULE}._read_installed_node_version", side_effect=["v20.11.0", "v22.22.1"]
        ), patch(f"{MODULE}.install_from_nodesource") as install:
            self.assertEqual(ensure_node(22, 13), (22, 22, 1))
            install.assert_called_once_with(22)

    def test_installs_on_colab_when_missing(self):
        """A missing Node.js is installed on Colab"""
        with patch(f"{MODULE}.is_colab", return_value=True), patch(
            f"{MODULE}._read_installed_node_version", side_effect=[None, "v22.13.0"]
        ), patch(f"{MODULE}.install_from_nodesource") as install:
            self.assertEqual(ensure_node(22, 13), (22, 13, 0))
            install.assert_called_once_with(22)

    def test_raises_when_installation_fails(self):
        """A failed upgrade raises"""
        with patch(f"{MODULE}.is_colab", return_value=True), patch(
            f"{MODULE}._read_installed_node_version", side_effect=["v20.11.0", "v20.11.0"]
        ), patch(f"{MODULE}.install_from_nodesource"):
            with self.assertRaises(RuntimeError):
                ensure_node(22, 13)

    def test_raises_outside_colab(self):
        """Nothing is installed outside Colab"""
        with patch(f"{MODULE}.is_colab", return_value=False), patch(
            f"{MODULE}._read_installed_node_version", return_value="v18.19.0"
        ), patch(f"{MODULE}.install_from_nodesource") as install:
            with self.assertRaises(RuntimeError):
                ensure_node(22, 13)
            install.assert_not_called()


class TestShowPage(unittest.TestCase):
    """Displaying a page served by the VM"""

    def test_prints_url_outside_colab(self):
        """The URL is printed outside Colab"""
        with patch(f"{MODULE}.is_colab", return_value=False), patch("builtins.print") as printed:
            self.assertIsNone(show_page("index.html", port=3000))
            printed.assert_called_once_with("Page: http://localhost:3000/index.html")

    def test_iframe_on_colab(self):
        """The page is shown in an iframe on Colab"""
        output = MagicMock()
        colab = types.SimpleNamespace(output=output)
        google = types.SimpleNamespace(colab=colab)
        with patch(f"{MODULE}.is_colab", return_value=True), patch.dict(
            sys.modules, {"google": google, "google.colab": colab}
        ):
            self.assertIsNone(show_page("/demos/card.html", port=3000, height=360))
            output.serve_kernel_port_as_iframe.assert_called_once_with(
                3000, path="/demos/card.html", height=360
            )


if __name__ == "__main__":
    unittest.main()

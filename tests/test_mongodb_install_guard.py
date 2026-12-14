#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Tests that %install_mongodb can be run again safely"""

import socket
import unittest
from unittest.mock import patch

from IPython.core.getipython import get_ipython
from IPython.testing.globalipapp import start_ipython

from classroom_extensions.mongodb_install import MongoDBInstaller

MODULE = "classroom_extensions.mongodb_install.MongoDBInstaller"


class TestInstallGuard(unittest.TestCase):
    """The installer skips what is already done"""

    @classmethod
    def setUpClass(cls):
        cls.installer = MongoDBInstaller((start_ipython() or get_ipython()))

    def run_magic(self, line="", installed=True, running=True, starts=True):
        """Run magic"""
        with patch(f"{MODULE}.is_installed", side_effect=[installed, True]), patch(
            f"{MODULE}.is_running", return_value=running
        ), patch(f"{MODULE}.server_version", return_value="v8.0.4"), patch(
            f"{MODULE}.install_software"
        ) as install, patch(
            f"{MODULE}._start_mongodb", return_value=starts
        ) as start, patch(
            f"{MODULE}._meet_requirements", return_value=True
        ), patch(
            "builtins.print"
        ) as fake_print:
            self.installer.install_mongodb(line)
        printed = "\n".join(str(call.args[0]) for call in fake_print.call_args_list)
        return install, start, printed

    def test_second_run_installs_and_starts_nothing(self):
        """Second run installs and starts nothing"""
        install, start, printed = self.run_magic(installed=True, running=True)
        install.assert_not_called()
        start.assert_not_called()
        self.assertIn("already installed (version v8.0.4)", printed)
        self.assertIn("already running", printed)

    def test_installed_but_stopped_server_is_started(self):
        """Installed but stopped server is started"""
        install, start, printed = self.run_magic(installed=True, running=False)
        install.assert_not_called()
        start.assert_called_once()
        self.assertIn("MongoDB is running on port 27017", printed)

    def test_first_run_installs_and_starts(self):
        """First run installs and starts"""
        install, start, _ = self.run_magic(installed=False, running=False)
        install.assert_called_once_with("mongo")
        start.assert_called_once()

    def test_reinstall_forces_the_installation(self):
        """Reinstall forces the installation"""
        install, start, _ = self.run_magic("--reinstall", installed=True, running=True)
        install.assert_called_once_with("mongo")
        start.assert_not_called()

    def test_server_that_does_not_start_is_reported(self):
        """Server that does not start is reported"""
        with patch(f"{MODULE}._print_log_tail") as tail:
            _, _, printed = self.run_magic(installed=True, running=False, starts=False)
        self.assertIn("did not start", printed)
        tail.assert_called_once()

    def test_is_running_detects_a_listening_port(self):
        """Is running detects a listening port"""
        with socket.socket() as server:
            server.bind(("127.0.0.1", 0))
            server.listen()
            port = server.getsockname()[1]
            self.assertTrue(MongoDBInstaller.is_running(port))
        self.assertFalse(MongoDBInstaller.is_running(port))


if __name__ == "__main__":
    unittest.main()

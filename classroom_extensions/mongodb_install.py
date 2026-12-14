#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
An extension to install MongoDB and MongoDB Shell (mongosh).

Note: This extension assumes that you are working in Google Colab
running Ubuntu 22.04.
"""
from os import path
import os
import glob
import shutil
import socket
import subprocess
import time
from argparse import ArgumentParser
from IPython.core.magic import magics_class, line_magic, Magics
from .util import exec_cmd, get_os_release, is_colab

__all__ = ["load_ipython_extension", "unload_ipython_extension", "MongoDBInstaller"]

_START_DB_TIMEOUT = 30  # Seconds to wait for MongoDB to accept connections
_MONGOD_CONFIG = "/etc/mongod.conf"
_MONGOD_LOG = "/var/log/mongodb/mongod.log"
_DEFAULT_PORT = 27017
_SOFTWARE_DESC = {"mongo": "MongoDB"}

_INSTALL_CMDS = {
    "mongo": [
        "apt update -y",
        "apt-get install -y gnupg curl ca-certificates lsb-release",
        "mkdir -p /etc/apt/keyrings",
        """curl -fsSL https://www.mongodb.org/static/pgp/server-8.0.asc | \
             gpg -o /etc/apt/keyrings/mongodb-server-8.0.gpg \
             --dearmor --yes""",
        "echo 'deb [ arch=amd64,arm64 signed-by=/etc/apt/keyrings/mongodb-server-8.0.gpg ] "
        "https://repo.mongodb.org/apt/ubuntu '\"$(lsb_release -cs)\"'/mongodb-org/8.0 multiverse' "
        "| tee /etc/apt/sources.list.d/mongodb-org-8.0.list",
        "apt update -y",
        "apt-get install -y mongodb-org mongodb-mongosh",
    ],
}

_SAMPLE_DBS_URL = "https://github.com/neelabalan/mongodb-sample-dataset.git"


@magics_class
class MongoDBInstaller(Magics):
    """
    Implements the behaviour of the magic for installing MongoDB
    and MongoDB Shell on Google Colab.
    """

    in_notebook: bool
    _arg_parser: ArgumentParser

    def __init__(self, shell):
        super().__init__(shell=shell)
        self._arg_parser = self._create_parser()
        self.in_notebook = shell.has_trait("kernel")

    @staticmethod
    def _create_parser() -> ArgumentParser:
        parser = ArgumentParser()
        parser.add_argument(
            "-s",
            "--sample_dbs",
            action="store_true",
            help="To import the sample databases",
        )
        parser.add_argument(
            "--reinstall",
            action="store_true",
            help="Install the packages again even if MongoDB is already installed",
        )
        return parser

    @staticmethod
    def _meet_requirements() -> bool:
        """
        Check if running on Colab with the right Ubuntu release

        Returns:
            True if running on Google Colab on Ubuntu 2x.xx container
        """
        return is_colab() and get_os_release().startswith("2")

    @staticmethod
    def install_software(software: str) -> None:
        """Installs a given software"""
        description = _SOFTWARE_DESC.get(software)
        commands = _INSTALL_CMDS.get(software)

        print(f"Installing {description}...")
        try:
            for cmd in commands:
                exec_cmd(cmd)
            print(f"{description} is installed.")
        except RuntimeError as runtime_error:
            print(f"Error installing {description}: {runtime_error}")

    @staticmethod
    def import_sample_datasets() -> None:
        """Clones the git repository with multiple sample datasets and imports them"""
        local_clone = "sample_dbs"
        print("Cloning git repository with the sample datasets...")
        clone_path = path.join(os.getcwd(), local_clone)
        try:
            if not path.exists(clone_path):
                exec_cmd(f"git clone {_SAMPLE_DBS_URL} {local_clone}")
            else:
                print("Skipping git clone as local repository seems to exist.")

            datasets = [
                f
                for f in os.listdir(local_clone)
                if not f.startswith(".") and not path.isfile(path.join(local_clone, f))
            ]
            for dataset in datasets:
                dataset_path = path.join(clone_path, dataset)
                print(f"Importing dataset {dataset}...")
                for json_file in glob.glob(f"{dataset_path}/*.json"):
                    collection = path.splitext(path.basename(json_file))[0]
                    cmd = (
                        f"mongoimport --drop --host localhost --port 27017 "
                        f"--db {dataset} --collection {collection} --file {json_file}"
                    )
                    exec_cmd(cmd)
            print("Finished importing the sample datasets.")
        except RuntimeError as runtime_error:
            print(f"Error importing sample databases: {runtime_error}")

    @staticmethod
    def is_installed() -> bool:
        """Whether both the server (mongod) and the shell (mongosh) are installed"""
        return bool(shutil.which("mongod") and shutil.which("mongosh"))

    @staticmethod
    def is_running(port: int = _DEFAULT_PORT, host: str = "127.0.0.1") -> bool:
        """Whether a server accepts connections on the given port"""
        try:
            with socket.create_connection((host, port), timeout=1):
                return True
        except OSError:
            return False

    @staticmethod
    def server_version() -> str:
        """The version reported by mongod, or an empty string"""
        try:
            output = subprocess.run(
                ["mongod", "--version"],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return ""
        first_line = output.splitlines()[0] if output else ""
        return first_line.replace("db version", "").strip()

    @classmethod
    def _start_mongodb(cls, timeout: float = _START_DB_TIMEOUT) -> bool:
        """
        Starts mongod in the background and waits until it accepts connections

        Returns:
            True if the server is ready
        """
        command = ["mongod"]
        if path.exists(_MONGOD_CONFIG):
            command += ["--config", _MONGOD_CONFIG]
        with open(os.devnull, "wb") as devnull:
            subprocess.Popen(  # pylint: disable=consider-using-with
                command,
                stdout=devnull,
                stderr=devnull,
                start_new_session=True,
            )
        print("Waiting for the MongoDB server to start...")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cls.is_running():
                return True
            time.sleep(0.5)
        return False

    @staticmethod
    def _print_log_tail(lines: int = 20) -> None:
        if not path.exists(_MONGOD_LOG):
            return
        with open(_MONGOD_LOG, "r", encoding="utf-8", errors="replace") as log:
            tail = log.readlines()[-lines:]
        print(f"Last lines of {_MONGOD_LOG}:")
        print("".join(tail))

    @line_magic
    def install_mongodb(self, line: str):
        """
        Install MongoDB and MongoDB Shell, then start the server.

        The magic can be run again safely: it skips the installation when
        mongod and mongosh are already installed (unless --reinstall is
        given), and it does not start a second server when one already
        accepts connections.
        """

        if not self._meet_requirements():
            print(
                "Note: the magics for installing and configuring "
                "MongoDB may not work outside Google Colab"
            )

        args = self._arg_parser.parse_args(line.split() if line else "")

        if self.is_installed() and not args.reinstall:
            version = self.server_version()
            suffix = f" (version {version})" if version else ""
            print(f"MongoDB is already installed{suffix}.")
        else:
            self.install_software("mongo")
            if not self.is_installed():
                print("Error: mongod or mongosh is still missing after the installation.")
                return

        if self.is_running():
            print(f"MongoDB is already running on port {_DEFAULT_PORT}.")
        elif self._start_mongodb():
            print(f"MongoDB is running on port {_DEFAULT_PORT}.")
        else:
            print(f"Error: MongoDB did not start within {_START_DB_TIMEOUT} seconds.")
            self._print_log_tail()
            return

        if args.sample_dbs:
            self.import_sample_datasets()


def load_ipython_extension(ipython):
    """
    Loads the ipython extension

    Args:
        ipython: (InteractiveShell) The currently active `InteractiveShell` instance.

    Returns:
        None
    """
    try:
        mongodb_installer = MongoDBInstaller(ipython)
        ipython.register_magics(mongodb_installer)
        ipython.mongodb_installer = mongodb_installer
    except (NameError, AttributeError):
        print("IPython shell not available.")


def unload_ipython_extension(ipython):
    """Does some clean up"""

    try:
        del ipython.mongodb_installer
    except (NameError, AttributeError):
        print("IPython shell not available.")

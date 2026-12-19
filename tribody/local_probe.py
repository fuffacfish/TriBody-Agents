"""Lexical guards for startup discovery only."""
import os
import shutil


class NetworkPath(Exception):
    pass


def _network(path):
    value = os.fspath(path).strip(' "').replace("\\", "/")
    # Extended drive paths such as \\?\C:\tools are local drive syntax.
    if value.startswith(("//?/", "//./")) and value[5:7] == ":/":
        return False
    return value.startswith("//")


class LocalProbe:
    skipped = False

    def check(self, path):
        # A pinned target must not silently fall through to a different CLI.
        if _network(path):
            raise NetworkPath

    def which(self, name):
        self.check(name)
        entries = os.get_exec_path()
        local = [entry for entry in entries if not _network(entry)]
        if len(local) != len(entries):
            self.skipped = True
        return shutil.which(name, path=os.pathsep.join(local))

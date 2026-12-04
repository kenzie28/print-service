import os
from django.conf import settings
from subprocess import PIPE, Popen

base_dir = settings.BASE_DIR


def _run_command(command):
    p = Popen(command, stdout=PIPE, stderr=PIPE)
    output, errors = p.communicate()
    p.wait()
    return output, errors


def _run_script(script_path, *args):
    return _run_command(["/bin/bash", script_path, *args])


def printsystem(via, filename, ipaddress, printername):
    filename = os.path.join(base_dir, "tmp", filename)
    if via == "lpr":
        batpath = os.path.join(base_dir, "invt", "config", "print_lpr.sh")
        os.system("lpstat")
        _run_script(batpath, filename, ipaddress, printername)
    elif via == "samba":
        batpath = os.path.join(base_dir, "invt", "config", "print_samba.sh")
        _run_script(batpath, printername, filename)
    elif via == "copy":
        # Net use lpt1, lpt2, dst
        batpath = os.path.join(base_dir, "invt", "config", "print_copy.bat")
        _run_command([batpath, filename, printername])
    return "ok"

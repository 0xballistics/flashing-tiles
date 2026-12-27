"""Runs in the container before the app: carry on as whoever owns data/, so the files there always belong to one user."""
import os
import sys

owner = os.stat("/data")
if os.getuid() == 0 and owner.st_uid:
    os.setgroups([])
    os.setgid(owner.st_gid)
    os.setuid(owner.st_uid)
os.execvp(sys.argv[1], sys.argv[1:])

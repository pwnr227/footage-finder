"""Started by the shortcut. Marks this as the installed app, and then opens the window."""
import os
import sys

os.environ["FOOTAGE_APP"] = "1"
sys.argv = ["footage", "app"]
from footage.__main__ import main

main()

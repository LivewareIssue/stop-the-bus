"""Build the Lambda deployment package for the game tracker.

    python tracker/build.py [output.zip]

The package holds the handler, the page, and only the modules the rules agent needs. The
package's own __init__.py is left empty so that importing it does not pull in the command
line entry point and its dependencies.
"""

import sys
import zipfile
from pathlib import Path

ROOT: Path = Path(__file__).resolve().parent.parent
AGENT_MODULES: tuple[str, ...] = ("Card", "Datalog", "Deck", "Game", "Hand", "SimpleAgent")
SITE_FILES: tuple[str, ...] = (
    "handler.py",
    "rooms.py",
    "invites.py",
    "online.py",
    "trumps.py",
    "sevens.py",
    "blob.py",
    "blob_net.json",
    "whist.py",
    "whist_agent.py",
    "codenames.py",
    "codenames_words.json",
    "codenames_clues.txt",
    "word_sets.py",
    "codenames_vectors.bin",
    "money.py",
    "accounts.py",
    "store.py",
    "home.html",
    "play.html",
    "trumps.html",
    "sevens.html",
    "blob.html",
    "whist.html",
    "codenames.html",
    "word-sets.html",
    "blob-tracker.html",
    "tracker.html",
    "avatar.html",
    "login.html",
    "account.html",
    "settings.html",
    "site.css",
    "menu.css",
    "room.js",
    "tricks.js",
    "blob.js",
    "avatar.js",
    "accounts.js",
    "menu.js",
)


def build(output: Path) -> Path:
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
        for name in SITE_FILES:
            package.write(ROOT / "tracker" / name, name)
        package.writestr("stop_the_bus/__init__.py", "")
        for module in AGENT_MODULES:
            package.write(
                ROOT / "src" / "stop_the_bus" / f"{module}.py", f"stop_the_bus/{module}.py"
            )
    return output


if __name__ == "__main__":
    target: Path = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "tracker.zip"
    print(build(target))

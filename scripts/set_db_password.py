"""Safely put your Supabase database password into .env and test the connection.

Run:  .venv\\Scripts\\python scripts\\set_db_password.py          (opens a small window)
      .venv\\Scripts\\python scripts\\set_db_password.py --text   (types it in the terminal instead)
The password is never shown on screen and only goes into your local .env file.
"""
import re
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
ENV = ROOT / ".env"
LINE = re.compile(r"^DATABASE_URL=(postgres(?:ql)?://[^:]+:)(.*)(@[^\s]+)$", re.M)


def save_and_test(pw: str) -> tuple[bool, str]:
    pw = pw.strip()
    if not pw:
        return False, "No password entered. Nothing changed."
    text = ENV.read_text(encoding="utf-8") if ENV.exists() else ""
    m = LINE.search(text)
    if not m:
        return False, "Could not find the DATABASE_URL line in .env. Ask Claude to recreate it."
    ENV.write_text(text[:m.start()] + f"DATABASE_URL={m.group(1)}{quote(pw, safe='')}{m.group(3)}" + text[m.end():],
                   encoding="utf-8")
    try:
        import os
        from dotenv import load_dotenv
        load_dotenv(ENV, override=True)
        from app.db import DB
        DB(url=os.environ["DATABASE_URL"])
    except Exception as e:  # never show the password
        msg = str(e).replace(pw, "****").replace(quote(pw, safe=""), "****")
        if "password authentication failed" in msg:
            return False, ("Supabase says this password is wrong.\nIn Supabase: Reset password > Generate a password >"
                           " copy > Reset password. Then paste the new one here and try again.")
        return False, f"Could not connect: {msg[:300]}"
    return True, "Connected! Your database is ready.\nYou can close this window and tell Claude it worked."


def gui() -> None:
    import tkinter as tk
    root = tk.Tk()
    root.title("Supabase database password")
    root.geometry("520x260")
    root.attributes("-topmost", True)
    tk.Label(root, text="Paste your Supabase database password below\n(right-click > Paste, or Ctrl+V)",
             font=("Segoe UI", 11)).pack(pady=(16, 8))
    var = tk.StringVar()
    entry = tk.Entry(root, textvariable=var, show="•", width=40, font=("Segoe UI", 12))
    entry.pack(ipady=4)
    entry.focus_set()
    status = tk.Label(root, text="", font=("Segoe UI", 10), wraplength=480, justify="center")

    def paste(_event=None):
        try:
            var.set(root.clipboard_get().strip())
            entry.icursor("end")
        except tk.TclError:
            status.config(text="Nothing to paste: copy the password in Supabase first.", fg="#b45309")
        return "break"

    menu = tk.Menu(root, tearoff=0)
    menu.add_command(label="Paste", command=paste)
    entry.bind("<Button-3>", lambda e: menu.tk_popup(e.x_root, e.y_root))
    entry.bind("<Control-v>", paste)
    entry.bind("<Control-V>", paste)
    tk.Button(root, text="Paste from clipboard", command=paste).pack(pady=6)

    def go(_event=None):
        status.config(text="Testing the connection...", fg="#374151")
        root.update()
        ok, msg = save_and_test(var.get())
        status.config(text=("✅ " if ok else "❌ ") + msg, fg="#15803d" if ok else "#b91c1c")
        print("RESULT:", "CONNECTED" if ok else "FAILED")

    tk.Button(root, text="Save and test", command=go, font=("Segoe UI", 11, "bold")).pack(pady=4)
    entry.bind("<Return>", go)
    status.pack(pady=8)
    root.mainloop()


def text_mode() -> int:
    import getpass
    print("Paste your Supabase DATABASE password and press Enter (nothing will appear; that's normal).")
    ok, msg = save_and_test(getpass.getpass("Password: "))
    print(("\n✅ " if ok else "\n❌ ") + msg)
    return 0 if ok else 1


if __name__ == "__main__":
    if "--text" in sys.argv:
        sys.exit(text_mode())
    gui()

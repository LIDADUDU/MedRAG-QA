#!/usr/bin/env python3
"""P1 账号初始化：创建 admin（及可选测试用户），密码写 data/admin_bootstrap.txt。

用法（cwd = 仓库根）：
  python3 scripts/bootstrap_admin.py                # admin + tester，随机密码
  python3 scripts/bootstrap_admin.py --username admin --password 'xxx' --role admin
已有同名账号则跳过（不覆盖密码；改密用 --reset-password）。
"""
import argparse
import datetime
import os
import secrets
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from utils import auth as A  # noqa: E402

OUT = os.path.join(A.BASE_DIR, "data", "admin_bootstrap.txt")


def make_pw():
    return secrets.token_urlsafe(9)


def create(username, password, role, reset=False):
    A.ensure_auth_schema()
    with A._db() as conn:
        row = conn.execute("SELECT user_id FROM users WHERE username=?", (username,)).fetchone()
        if row is not None:
            if not reset:
                print("skip (exists):", username)
                return False
            conn.execute(
                "UPDATE users SET password_hash=? WHERE user_id=?",
                (A.hash_password(password), row["user_id"]),
            )
            conn.commit()
            print("password reset:", username)
            return True
        conn.execute(
            "INSERT INTO users(username,password_hash,role,status,created_at) VALUES(?,?,?,?,?)",
            (username, A.hash_password(password), role, "active",
             datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
        )
        conn.commit()
    print("created: %s (%s)" % (username, role))
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--username", default=None)
    ap.add_argument("--password", default=None)
    ap.add_argument("--role", default="admin", choices=["admin", "user"])
    ap.add_argument("--reset-password", action="store_true")
    ap.add_argument("--with-tester", action="store_true", default=True)
    args = ap.parse_args()

    lines = ["# P1 bootstrap credentials  %s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
             "# 首次登录后请尽快改密（P3 提供改密界面）；此文件勿入库、勿外传。"]
    if args.username:
        pw = args.password or make_pw()
        if create(args.username, pw, args.role, reset=args.reset_password):
            lines.append("%s  %s  %s" % (args.username, pw, args.role))
    else:
        pw = args.password or make_pw()
        if create("admin", pw, "admin", reset=args.reset_password):
            lines.append("admin  %s  admin" % pw)
        tpw = make_pw()
        if create("tester", tpw, "user", reset=args.reset_password):
            lines.append("tester  %s  user" % tpw)

    with open(OUT, "w", encoding="utf-8") as fp:
        fp.write("\n".join(lines) + "\n")
    print("credentials ->", OUT)


if __name__ == "__main__":
    main()

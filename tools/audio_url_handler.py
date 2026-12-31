# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///
"""ブラウザのブックマークレットから、開いているページの音声概要を作る（Windows 専用）。

ブックマークレットは notebooklm-audio:<ページの URL の base64url> を開き、Windows がこのスクリプトを起動する。
URL を検査して audio_overview.py --input に渡し、受け付けと結果を Windows の通知で知らせる。

使い方:
  audio_url_handler.py --register     専用リンクと通知の送り主をユーザーのレジストリに登録し、ブックマークレットを表示する
  audio_url_handler.py --unregister   登録を消す
  audio_url_handler.py <専用リンク>   Windows が呼ぶ
記録は台帳と同じ場所の url_handler.log に残す。
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from xml.sax.saxutils import escape, quoteattr

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import audio_jobs as jobs  # noqa: E402

SCHEME = "notebooklm-audio"
APP_ID = "kui.NotebookLMAudio"
APP_NAME = "NotebookLM 音声概要"
SCHEME_KEY = rf"Software\Classes\{SCHEME}"
APP_KEY = rf"Software\Classes\AppUserModelId\{APP_ID}"
LOG_PATH = jobs.JOBS_DIR / "url_handler.log"
MAX_LINK = 8000
# XML に書けない文字。残すと通知が出ない（エラー文には、端末の色付けの ESC などが入りうる）。
NOT_XML_RE = re.compile(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
BOOKMARKLET = (
    f"javascript:void(location.href='{SCHEME}:'"
    "+btoa(location.href).replace(/\\+/g,'-').replace(/\\//g,'_').replace(/=+$/,''))"
)
# 文面は環境変数で渡し、PowerShell のコードに埋め込まない。
TOAST_PS = """
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] > $null
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml($env:TOAST_XML)
$t = New-Object Windows.UI.Notifications.ToastNotification $x
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:TOAST_APP_ID).Show($t)
"""


def log(msg: str) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now().astimezone().isoformat(timespec='seconds')} {msg}\n")


def url_from_args(args: list[str]) -> str:
    """専用リンクから URL を取り出す。どのサイトからも開けるリンクなので、形の合わないものはすべて拒む。"""
    if len(args) != 1 or len(args[0]) > MAX_LINK:
        raise ValueError("リンクの形が正しくありません")
    m = re.fullmatch(rf"{SCHEME}:([A-Za-z0-9_-]+)", args[0])
    if not m:
        raise ValueError("リンクの形が正しくありません")
    try:
        url = base64.b64decode(m[1] + "=" * (-len(m[1]) % 4), altchars=b"-_", validate=True).decode("ascii")
        parts = urlsplit(url)
    except ValueError as e:
        raise ValueError("リンクから URL を読み取れません") from e
    if not re.fullmatch(r"[!-~]+", url) or parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("http(s) のページではありません")
    return url


def summarize(out: dict) -> tuple[str, str, str | None]:
    """audio_overview.py の結果を、通知の題・本文・押したときに開く URL にする。"""
    job = (out.get("jobs") or [{}])[0]
    outcome = job.get("outcome")
    lines = [job["notebook_title"]] if job.get("notebook_title") else []
    if outcome == "started":
        title = "音声概要を「後で生成」で予約しました" if job.get("deferred") else "音声概要の生成を始めました"
    elif outcome in ("waiting_quota", "waiting_notebook_slot"):
        title = "音声概要を保留にしました"
        reason = "使用量の枠が足りません" if outcome == "waiting_quota" else "ノートブック数が上限です"
        lines.append(f"{reason}。Claude Code で「音声概要のキューを処理して」と頼むと再開します")
    else:
        title = "音声概要を作れませんでした"
        lines.append(str(out.get("fatal") or job.get("error") or "原因不明")[:200])
        if outcome in ("error", "not_processed"):
            lines.append("Claude Code で「音声概要のキューを処理して」と頼むと再開します")
    report = job.get("source_report") or {}
    bad = sum(len(report.get(k) or []) for k in ("failed", "not_found", "timed_out", "add_errors"))
    notes = []
    if bad:
        notes.append(f"追加できなかったソース {bad} 件")
    if report.get("warning"):
        notes.append("本文が薄いソースあり")
    if any(e.get("note") for e in out.get("expanded") or []):
        notes.append("元記事はソースに含まれていません")
    if deleted := job.get("deleted_notebooks"):
        notes.append(f"上限のため古いノートブックを {len(deleted)} 件削除")
    if notes:
        lines.append("、".join(notes))
    return title, "\n".join(lines), job.get("notebook_url")


def toast_xml(title: str, body: str, url: str | None) -> str:
    launch = f' activationType="protocol" launch={quoteattr(url)}' if url else ""
    title, body = (escape(NOT_XML_RE.sub("", s)) for s in (title, body))
    return (
        f'<toast{launch}><visual><binding template="ToastGeneric">'
        f"<text>{title}</text><text>{body}</text></binding></visual></toast>"
    )


def run_hidden(cmd: list[str], timeout: float | None = None, **env: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout, cwd=TOOLS.parent,
        env={**os.environ, **env}, creationflags=subprocess.CREATE_NO_WINDOW,
    )


def notify(title: str, body: str, url: str | None = None) -> None:
    log(f"notify: {title} / {body!r}")
    encoded = base64.b64encode(TOAST_PS.encode("utf-16-le")).decode()
    try:
        proc = run_hidden(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded], 30,
            TOAST_XML=toast_xml(title, body, url), TOAST_APP_ID=APP_ID,
        )
        if proc.returncode or b'S="Error"' in proc.stderr:
            log("toast failed: " + proc.stderr.decode("utf-8", "replace")[-500:])
    except (OSError, subprocess.SubprocessError) as e:
        log(f"toast failed: {e!r}")


def create_overview(url: str) -> dict:
    # 期限は付けない。Windows では期限が来ても孫プロセスの終了まで待ち、成功した結果を捨てて失敗と扱ってしまう。
    proc = run_hidden(["uv", "run", "--quiet", "--script", str(TOOLS / "audio_overview.py"), "--input", url])
    stdout = proc.stdout.decode("utf-8", "replace").strip()
    log(f"exit={proc.returncode} {stdout}")
    try:
        return json.loads(stdout.splitlines()[-1])
    except (IndexError, ValueError):
        stderr = proc.stderr.decode("utf-8", "replace").strip()
        log(f"stderr: {stderr}")
        return {"fatal": stderr[-200:] or f"終了コード {proc.returncode}"}


def handle(args: list[str]) -> int:
    try:
        url = url_from_args(args)
    except ValueError as e:
        log(f"rejected: {str(args)[:300]}")
        notify("音声概要を作れませんでした", str(e))
        return 1
    log(f"url: {url}")
    notify("音声概要の作成を受け付けました", url)
    try:
        out = create_overview(url)
    except (OSError, subprocess.SubprocessError) as e:
        out = {"fatal": repr(e)}
    notify(*summarize(out))
    return 0


def find_uvw() -> str:
    """uvw.exe の場所。mise の shim はコンソール用の実行ファイルで、黒い画面が出るので使わない。"""
    # uv の標準のインストール先を先に見る（PATH には、ほかのアプリに同梱された uvw.exe もありうる）。
    for d in [str(Path.home() / ".local/bin"), *os.environ.get("PATH", "").split(os.pathsep)]:
        if d and "mise" not in Path(d).parts and (p := shutil.which("uvw.exe", path=d)):
            return p
    raise SystemExit("uvw.exe が見つかりません。uv をインストールしてください")


def register() -> int:
    import winreg

    command = f'"{find_uvw()}" run --quiet --gui-script "{Path(__file__).resolve()}" "%1"'
    values = [
        (SCHEME_KEY, "", f"URL:{APP_NAME}"),
        (SCHEME_KEY, "URL Protocol", ""),
        (rf"{SCHEME_KEY}\shell\open\command", "", command),
        (APP_KEY, "DisplayName", APP_NAME),
    ]
    for key, name, value in values:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
    print(f"登録しました: {command}\n\nブックマークの URL に入れる文字列:\n{BOOKMARKLET}")
    return 0


def unregister() -> int:
    import winreg

    for key in (rf"{SCHEME_KEY}\shell\open\command", rf"{SCHEME_KEY}\shell\open", rf"{SCHEME_KEY}\shell", SCHEME_KEY, APP_KEY):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
        except FileNotFoundError:
            pass
    print("登録を消しました")
    return 0


def main(args: list[str]) -> int:
    if args == ["--register"]:
        return register()
    if args == ["--unregister"]:
        return unregister()
    return handle(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

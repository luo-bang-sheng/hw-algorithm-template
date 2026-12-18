import argparse
import io
import hashlib
import json
import base64
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote, urlsplit

import qrcode
import zxingcpp
from PIL import Image
from playwright.sync_api import sync_playwright, Error, TimeoutError as PlaywrightTimeout

CONFIG = Path(__file__).with_name("config.json")
STATE = Path.home() / ".hwjudge" / "state.json"


class LoginRequired(ValueError):
    pass


def table_rows(page):
    cells = page.locator(".tiny-grid__body-wrapper:visible tbody tr:visible").evaluate_all(
        "rows => rows.map(r => Array.from(r.cells, c => c.innerText.trim()))")
    rows = []
    for row in cells:
        if len(row) < 5 or not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", row[2]):
            return None
        name, stage, date, score, message = row[:5]
        key = hashlib.sha256(repr((name, stage, date)).encode()).hexdigest()[:16]
        success = message.lower() in ("success", "成功", "评测成功") and re.fullmatch(r"-?\d+(?:\.\d+)?", score)
        rows.append(dict(id="table-" + key, name=name, created_time=date, score=score,
                         status="completed" if success else "unknown",
                         message="success" if success else message))
    if rows and len({r["id"] for r in rows}) != len(rows):
        raise ValueError("表格有重复记录，无法可靠区分提交")
    return rows or None


def history(page, url, source=None):
    responses = []

    def capture(response):
        parsed = urlsplit(response.url)
        if (parsed.scheme == "https" and (parsed.hostname or "").endswith(".huaweicloud.com")
                and parsed.path.rstrip("/").endswith("/get-competition-works")
                and response.request.method in ("GET", "POST")):
            responses.append(response)

    page.on("response", capture)
    try:
        print("正在打开比赛提交页…", flush=True)
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        start = time.monotonic()
        report_at = start + 8
        problem = "未收到提交历史接口响应"
        signed_out = None
        while time.monotonic() - start < 60:
            if time.monotonic() >= report_at:
                print(f"正在读取提交历史，已等待 {int(time.monotonic()-start)} 秒…", flush=True)
                report_at += 10
            while responses:
                response = responses.pop(0)
                if response.status in (401, 403):
                    raise LoginRequired(f"提交历史 HTTP {response.status}，请检查登录或参赛权限")
                problem = f"提交历史 HTTP {response.status}，未取得有效记录"
                if response.ok and source != "table":
                    try:
                        payload = response.json()
                    except (Error, ValueError):
                        continue
                    rows = payload.get("results") if isinstance(payload, dict) else None
                    if isinstance(rows, list) and all(isinstance(r, dict) and r.get("id") and r.get("name") for r in rows):
                        return [dict(r, id=str(r["id"])) for r in rows]
            body = page.locator("body").inner_text(timeout=10000)
            if "您尚未登录" in body or page.url.startswith("https://auth.huaweicloud.com/"):
                signed_out = signed_out or time.monotonic()
                if time.monotonic() - signed_out > 8:
                    raise LoginRequired("比赛页仍显示未登录，请重新运行 login 并在手机确认")
            else:
                signed_out = None
                if time.monotonic() - start > 5 and source != "api" and page.url.split("?")[0].rstrip("/") == url:
                    rows = table_rows(page)
                    if rows:
                        return rows
                    if ("上传你的作品" in body and "【上传次数】" in body
                            and "登录" not in body.splitlines() and "退出登录" in body
                            and time.monotonic() - start > 12):
                        return []
            page.wait_for_timeout(500)
        hints = [s for s in ("未报名", "请先报名", "尚未组队", "未开始", "已结束", "上传作品", "提交时间") if s in body]
        raise ValueError(f"{problem}，页面识别到 {'、'.join(hints) or '无比赛内容'}。请检查网络和参赛状态")
    finally:
        page.remove_listener("response", capture)


def upload(page, path, config):
    button = page.get_by_role("button", name=config["upload_button"], exact=True)
    button.wait_for(state="visible")
    clicked = False
    try:
        with page.expect_file_chooser(timeout=4000) as chooser:
            button.click()
            clicked = True
    except PlaywrightTimeout:
        inputs = page.locator("input[type=file]")
        if not clicked or inputs.count() != 1:
            raise
        inputs.set_input_files(path)
    else:
        chooser.value.set_files(path)
    if config.get("confirm_button"):
        page.get_by_role("button", name=config["confirm_button"], exact=True).click()


def identify(rows, previous, name):
    ids = {r["id"] for r in rows if r["id"] not in previous and r["name"] == name}
    if len(ids) > 1:
        raise ValueError("出现多条同名新记录，请用 list 核对")
    return next(iter(ids), None)


def display(row):
    print(row["id"], row.get("created_time", ""), row["name"], row.get("status"),
          row.get("message"), "分数", row.get("score"), flush=True)


def record(url, event, **fields):
    folder = CONFIG.parent.parent / "runs" / url.split("/")[-2]
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "events.jsonl").open("a", encoding="utf-8") as log:
        print(json.dumps(dict(time=time.time(), event=event, **fields),
                         ensure_ascii=False), file=log)


def watch(page, url, rows, args):
    previous = {r["id"] for r in rows}
    target = getattr(args, "id", None)
    key = target or (rows[0]["id"] if rows else None)
    source = ("table" if key.startswith("table-") else "api") if key else None
    deadline = time.monotonic() + args.timeout
    last = None
    while time.monotonic() < deadline:
        if args.command == "submit":
            page.wait_for_timeout(args.interval * 1000)
            rows = history(page, url, source)
            target = target or identify(rows, previous, args.file.name)
        for row in rows:
            if row["id"] != target:
                continue
            display(row)
            result = {k: row.get(k) for k in ("id", "name", "status", "message", "score")}
            if url and result != last:
                record(url, "evaluation", sha256=getattr(args, "digest", None), **result)
                last = result
            status = str(row.get("status")).lower()
            message = str(row.get("message")).lower()
            if status in {"failed", "failure", "error", "rejected", "internal_error"} or message in {"failed", "internal_error"}:
                return 1
            if status == "completed" and message == "success" and row.get("score") not in (None, ""):
                return 0
            break
        else:
            print("等待提交记录…", flush=True)
        if args.command == "wait":
            page.wait_for_timeout(args.interval * 1000)
            rows = history(page, url, source)
    raise ValueError(f"等待超时，记录 ID {target or '尚未确定'}")


def render(data):
    qr = qrcode.QRCode(border=4)
    qr.add_data(data, optimize=0)
    matrix = qr.get_matrix()
    matrix.append([False] * len(matrix))
    for a, b in zip(matrix[::2], matrix[1::2]):
        print("".join("█▀▄ "[2 * int(x) + int(y)] for x, y in zip(a, b)))
    sys.stdout.flush()


def login(page, url):
    context = page.context
    polls = 0
    landing = None

    def on_response(response):
        nonlocal polls
        parsed = urlsplit(response.url)
        if parsed.hostname == "auth.huaweicloud.com" and parsed.path.endswith("/status"):
            polls += 1
            if not response.ok:
                print(f"扫码状态请求异常 HTTP {response.status}", flush=True)

    def on_navigation(frame):
        nonlocal landing
        if frame == frame.page.main_frame and frame.url.startswith("https://developer.huaweicloud.com/"):
            if landing is None:
                print("已跳转至开发者网站，正在等待登录会话生效…", flush=True)
            landing = frame.page

    def attach(tab):
        tab.on("framenavigated", on_navigation)
        on_navigation(tab.main_frame)

    page.on("framenavigated", on_navigation)
    context.on("page", attach)
    context.on("response", on_response)
    try:
        return await_login(page, url, lambda: landing, lambda: polls)
    finally:
        context.remove_listener("page", attach)
        context.remove_listener("response", on_response)
        for tab in context.pages:
            tab.remove_listener("framenavigated", on_navigation)


def await_login(page, url, landing, polls):
    print("正在加载华为云扫码登录页…", flush=True)
    service = quote(url.removesuffix("/submission") or "https://developer.huaweicloud.com/", safe="")
    page.goto(f"https://auth.huaweicloud.com/authui/login.html?service={service}&locale=zh-cn#/login",
              wait_until="domcontentloaded")
    end = time.monotonic() + 180
    last = None
    next_report = time.monotonic() + 10
    previous_hint = ""
    while time.monotonic() < end:
        if landing() and not landing().is_closed():
            page = landing()
        if page.url.startswith("https://developer.huaweicloud.com/"):
            # Let the developer portal finish processing the SSO redirect.
            try:
                if url:
                    page.get_by_text(re.compile(r"^(赛事介绍|提交作品|赛题详情)$")).first.wait_for(timeout=30000)
                else:
                    page.wait_for_load_state("domcontentloaded", timeout=30000)
            except PlaywrightTimeout:
                pass
            page.wait_for_timeout(3000)
            if page.url.startswith("https://developer.huaweicloud.com/"):
                return page
            continue
        if time.monotonic() >= next_report:
            print(f"等待华为云确认登录，已收到 {polls()} 次扫码状态响应…", flush=True)
            next_report = time.monotonic() + 10
        try:
            body = page.locator("body").inner_text(timeout=1500)
        except Error:
            if page.is_closed() and not landing():
                raise ValueError("登录页已关闭，请重新运行 login")
            continue
        hint = next((s for s in ("二维码已失效", "二维码已过期", "扫码成功", "已扫码", "请在手机上确认", "安全验证", "身份验证") if s in body), "")
        if hint and hint != previous_hint:
            print(f"登录页提示：{hint}", flush=True)
        previous_hint = hint
        if hint in ("二维码已失效", "二维码已过期"):
            raise ValueError("二维码已过期，请重新运行 login")
        canvas = page.locator("#loginQRCodeDiv")
        if canvas.is_visible():
            try:
                data = canvas.evaluate("e=>e.toDataURL()", timeout=1500)
            except Error:
                continue
            im = Image.open(io.BytesIO(base64.b64decode(data.split(",")[1])))
            code = zxingcpp.read_barcode(im.resize((900, 900), 0), formats=zxingcpp.BarcodeFormat.QRCode)
            if code and code.bytes != last:
                print("请用华为云 APP 扫码并确认登录，勿分享二维码。")
                render(code.bytes)
                last = code.bytes
        page.wait_for_timeout(1200)
    raise ValueError("扫码登录超时，请重新运行 login。如需额外验证，请在手机端查看提示。")


SUBMISSION = re.compile(r"https://developer\.huaweicloud\.com/competition/information/[0-9]+/submission")


def prompt_url():
    while True:
        try:
            url = input("请粘贴本场比赛提交网址（以 /submission 结尾）：").strip().rstrip("/")
        except EOFError:
            raise ValueError("无法交互输入，请在终端运行 login 或用 --url 指定提交页") from None
        if SUBMISSION.fullmatch(url):
            return url
        print("网址无效，请复制华为云比赛的提交作品页完整链接。")


def main():
    parser = argparse.ArgumentParser(description="华为云比赛命令行判分")
    parser.add_argument("--url", help="本次运行的提交网址")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("login", help="扫码登录")
    sub.add_parser("list", help="显示近期提交")
    submit = sub.add_parser("submit", help="上传一次并等待成绩")
    submit.add_argument("file", type=Path)
    wait = sub.add_parser("wait", help="继续等待已有提交")
    wait.add_argument("id")
    for cmd in (submit, wait):
        cmd.add_argument("--interval", type=int, default=15)
        cmd.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    config = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    url = (args.url or config["url"]).strip().rstrip("/")
    if (url or args.url is not None) and not SUBMISSION.fullmatch(url):
        parser.error("请输入华为云比赛提交页完整网址")
    if args.command == "submit" and (not args.file.is_file() or not args.file.stat().st_size):
        parser.error("作品文件不存在或为空")
    if getattr(args, "interval", 1) < 1 or getattr(args, "timeout", 1) < 1:
        parser.error("时间参数必须为正整数")
    state = STATE
    state.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=config["channel"] or None, headless=True)
        try:
            saved = state.exists() and args.command != "login"
            ctx = browser.new_context(storage_state=state if saved else None, locale="zh-CN")
            page = ctx.new_page()
            if not saved:
                page = login(page, url)
                ctx.storage_state(path=state)
                state.chmod(0o600)
                print("扫码跳转完成。", flush=True)
            first_setup = not url
            if first_setup:
                url = prompt_url()
            try:
                rows = history(page, url)
            except LoginRequired:
                if not saved:
                    raise
                print("读取历史失败，尝试重新登录")
                page = login(page, url)
                rows = history(page, url)
            ctx.storage_state(path=state)
            state.chmod(0o600)
            if first_setup:
                config["url"] = url
                CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                print("已保存比赛提交网址", url)
            if args.command == "login":
                print(f"登录成功，已读取 {len(rows)} 条提交记录")
            elif args.command == "list":
                if not rows:
                    print("暂无提交")
                for row in rows:
                    display(row)
            else:
                if args.command == "submit":
                    digest = hashlib.sha256()
                    with args.file.open("rb") as stream:
                        for block in iter(lambda: stream.read(1048576), b""):
                            digest.update(block)
                    args.digest = digest.hexdigest()
                    record(url, "attempt", name=args.file.name, sha256=args.digest)
                    print("准备上传", args.file.name, url, flush=True)
                    upload(page, args.file.resolve(), config)
                return watch(page, url, rows, args)
        finally:
            browser.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except (Error, ValueError, OSError, KeyError, KeyboardInterrupt) as exc:
        print("操作中断", str(exc).splitlines()[0][:200] if str(exc) else "", file=sys.stderr)
        if "submit" in sys.argv:
            print("若已选择作品，请先用 list 核对，避免重复提交。", file=sys.stderr)
        sys.exit(2)

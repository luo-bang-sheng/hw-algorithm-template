# 华为云比赛 CLI

在项目根目录用 PowerShell 运行。需要 Python 3.10+ 和 Edge。新机器先执行

```powershell
python -m venv .hwenv
.\.hwenv\Scripts\python.exe -m pip install -r mcp\requirements.txt
```

使用深色背景的 Windows Terminal，窗口足够宽以免二维码换行。首次运行 login，用华为云 APP 扫码并确认，跳转后在终端粘贴比赛提交网址。读取历史成功后自动保存到本项目 config.json。后续命令复用该网址，--url 只对本次生效。login 会重新登录。额外验证码或二次验证未自动处理。

```powershell
.\mcp\hw.cmd login
.\mcp\hw.cmd list
.\mcp\hw.cmd submit .\solution.zip --interval 15 --timeout 900
.\mcp\hw.cmd wait 记录ID
.\mcp\hw.cmd --url https://developer.huaweicloud.com/competition/information/1300000410/submission list
```

修改 config.json 的 url 可长期切换比赛。upload_button 是上传按钮文字，若网站需要二次点击确认，填写 confirm_button。工具在后台使用无头 Edge，读取页面返回的近期提交历史。登录状态保存在用户目录 .hwjudge/state.json，包含敏感凭据，请勿分享，删除该文件可清除本地会话。

submit 会真实上传指定文件一次。等待期间请勿同时提交同名文件或修改文件。只识别历史中新增的同名文件，再按 ID 查分。网站改名、接口变化、记录翻页或登录过期可能导致查询失败。遇到超时先 list 核实，再用 wait 继续。退出码 0 表示成功，1 表示评测失败，2 表示操作异常或超时。间隔和等待时间单位均为秒。

参考 https://github.com/Z26C03Y25/Huawei-Embedded-Software-Competition-Algorithm-Group/tree/HEAD/automation/online_judge

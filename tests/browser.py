import os

from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=os.getenv("BROWSER_BIN"))
    t = b.new_page(viewport={"width": 1440, "height": 900})
    t.set_default_timeout(6000)
    t.on("pageerror", lambda x: print("error", x))
    t.on("console", lambda x: print(x.text[:180]) if x.type == "error" else None)
    t.goto("http://127.0.0.1:8080")
    t.get_by_label("管理员密码").fill(os.environ["WH_PASSWORD"])

    def click(s):
        t.get_by_text(s, exact=True).first.click()

    click("登录")
    click("载入示例")
    assert t.get_by_text("预算", exact=True).count() == 0
    click("开始改写")
    t.get_by_text("已通过", exact=True).first.wait_for()
    t.reload()
    t.get_by_text("已通过", exact=True).first.wait_for()
    t.get_by_text("Token 用量未知", exact=False).first.wait_for()
    t.screenshot(path="/tmp/desk.png")
    t.locator('[aria-label="最终文本"]').press("End")
    t.keyboard.insert_text("修改")
    click("保存副本")
    t.get_by_text("已保存独立修订", exact=False).wait_for()
    t.set_viewport_size({"width": 390, "height": 844})
    t.wait_for_timeout(200)
    t.screenshot(path="/tmp/mob.png")
    assert t.evaluate("document.documentElement.scrollWidth") == 390
    t.get_by_title("任务历史").click()
    click("详情")
    t.get_by_title("模型管理").click()
    click("模型")
    click("编辑")
    t.get_by_text("保存配置").wait_for()
    print("ok")

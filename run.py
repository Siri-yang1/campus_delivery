"""启动入口：python run.py

首次运行会自动建库（2 号 schema + 12 笔历史订单）。
需要热重载/调试页时设置环境变量 APP_DEBUG=1。
"""

import os

from config import DB_PATH
from web import create_app

if not os.path.exists(DB_PATH):
    import seed

    print("未发现数据库，正在初始化演示数据 ...")
    seed.build()

app = create_app()

if __name__ == "__main__":
    debug = bool(os.environ.get("APP_DEBUG"))
    app.run(host="127.0.0.1", port=5000, debug=debug)

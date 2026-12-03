"""全局配置：路径、演示时钟基准、业务常数。

所有业务常数集中在这里，改一处即可影响整个原型，
报告里引用这些数字时也不必到代码里翻找。
"""

import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DB_PATH = os.path.join(BASE_DIR, "data", "app.db")
SCHEMA_PATH = os.path.join(BASE_DIR, "data", "schema.sql")
CLOCK_FILE = os.path.join(BASE_DIR, "data", "clock.json")

# 演示时钟起点：与 2 号样例数据同一天，但早于样例订单，便于现场下单
DEMO_START = "2026-12-04 11:00:00"

# ---- 业务常数（与 4 号交付稿一致）----
PROMISE_MINUTES = 15          # 取餐后承诺送达时长
ACCEPT_TIMEOUT_MINUTES = 10   # 支付后商家未接单，系统自动取消
UNPAID_TIMEOUT_MINUTES = 15   # 下单后未支付，系统自动取消
REASSIGN_SECONDS = 90         # 派单后未取餐，自动改派
AUTO_COMPLETE_MINUTES = 30    # 送达后学生未确认，自动完成
MAX_ASSIGNMENTS = 3           # 自动改派上限，防止无限循环

CROSS_CAMPUS_FEE = 600        # 跨校区配送费（分）
SAME_CAMPUS_FEE = 300         # 同校区配送费（分）
PACKAGING_FEE = 200           # 打包费（分）

# 演示身份（无登录，顶部切换角色）
DEFAULT_USER_ID = "S1001"

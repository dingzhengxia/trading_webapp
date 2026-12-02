# 项目长期备忘

## 用户偏好
- 信号方向配色：**红跌绿涨**（做多🟢绿、做空🔴红），不是中国传统的红涨绿跌。前端 directionColor 和钉钉推送 _DIRECTION_LABEL 都要用这套。
- 钉钉推送策略：静态币（BTC/ETH/BNB）实时全推；其它币成交量达到量能倍数（signal_push_volume_multiplier）才推送。
- 信号扫描范围 Top 30（signal_scan_top_n=30），用户说 Top 多少无所谓。
- **硬性要求：不允许存在 ≥10 行的重复代码段没合并**；重构优先，能复用必须复用（PageCard/PositionsPanel/AppDockFooter 等共享组件已建立，改动页面时优先复用）。
- 关注性能与 Binance API 限流合规：所有信号扫描 REST 必须经 RestGuardian；扫描已并发化。
- **止盈止损只保留仓位保护 v2**：固定 SL/TP 条件单链路已停用。每笔开仓是独立 lot（自己的成交价/四档/R/TP/峰值/止损），加仓新建 lot 不 rebase 老笔，外部减仓按比例分摊、价格不变。

## 项目结构要点
- 信号链路统一入口：backend/app/signals/dispatcher.py（展示 → 钉钉推送独立task → 自动开仓）。
- 前端部署：frontend/dist 被 gitignore，Docker 构建时重新打包；改动需服务器重跑 ./deploy.sh。
- 服务器 43.167.206.29:8000，API Key 见用户提供的密码。
- 测试：pytest 全量在 backend/ 下运行，不用 pytest-asyncio（async 测试用 asyncio.run）。
- APK：mobile-apk/ 零依赖 WebView 壳，前端产物打进 assets 本地加载（appassets.local 拦截），API/WS 走 .env.apk 的 VITE_API_BASE；GitHub Actions 云端打包并发布 Release；App 启动自动查 releases/latest 提示更新——发新版需 bump versionName。

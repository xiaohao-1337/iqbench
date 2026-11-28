# IQBench

Rockchip 通用平台 ISP 调试工具。通过 SSH 连接后，选择采集链路、IQ 文件及场景，按运行时回读结果调节参数，并将已确认的改动导出到本机。

## 使用

从项目根目录创建虚拟环境，安装依赖并启动桌面程序。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe launch.py
```

连接信息默认留空，由使用者填写。目标环境需提供 Python 3.10 或更高版本、media-ctl 及可访问的 RKAIQ 调参接口。可调项目取决于 IQ 格式和接口回读结果。

在标定页可输入精确数值、拖动滑块或绘制曲线。3D LUT 默认叠加显示完整 RGB 曲线；滚轮在指针处缩放，点击「回到全图」复位。拖动后松开提交，Esc 取消当前笔画。按 F1 可查看离线参数示意。

## 构建

源码依赖见 requirements.txt。打包前安装 requirements-build.txt 中的构建依赖，将与分发组件版本匹配的完整上游许可原文备于 packaging/licenses/，再运行 packaging/build.ps1。分发二进制时应随包提供适用的许可、权利声明及对应源码获取信息。包内许可收集流程见 packaging/notices.py。

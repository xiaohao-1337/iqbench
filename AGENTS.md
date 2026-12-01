# IQBench 工程协作指南

本指南适用于整个仓库。IQBench 是通过 SSH 连接 Rockchip 板卡的 Windows 桌面 ISP 调试工具。桌面端负责交互和本地导出，板端通过 RKAIQ 接口读取状态并应用调参请求。

## 开发与测试

在仓库根目录使用 PowerShell。首次配置开发环境时执行以下命令。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

启动桌面程序使用 `.\.venv\Scripts\python.exe launch.py`。运行本地单元测试使用以下命令，无需连接板卡。

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

WSL 中的 SDK 编译和打包由用户手动执行，仅在用户明确要求时运行相应命令。Windows 桌面分发包的依赖和构建步骤见 [README.md](README.md#构建)。实际设备的 SSH 连接信息保留在本机，可在登录界面填写，或使用本地 `device.local.json`。

## 修改 ISP 参数时

- 先查 [板端与桌面端共用的控件定义](board/rkaiq_controls.py)，核对 RKAIQ 路径、枚举、单位和缩放。运行时参数的读取、写入、回读确认和 IQ 导出在 [板端桥接层](board/rkaiq_bridge.py)。
- 修改模式或依赖关系时，同时核对板端写入条件和[桌面调参面板](rkaiq_desktop/workbench.py)的显示条件。区分“允许预置”和“当前生效”。例如，自动白平衡下，手动白平衡增益和手动色温不参与当前输出，自动算法使用的增益偏移和色调表按各自的启用条件参与计算。
- 修改按 ISO、光源或场景选择的数组和曲线时，在[板端标定定义](board/rkaiq_calibration.py)核对表的维度、索引和适用条件，再核对[桌面标定编辑器](rkaiq_desktop/calibration.py)。导出应保留目标场景中的其他配置，并沿用现有冲突处理流程。
- 参数含义或生效条件变化时，同步检查 [F1 参数说明](rkaiq_desktop/guide_topics.py)。运行时依赖的回归用例见 [test_control_dependencies.py](tests/test_control_dependencies.py)，标定和导出的用例见 [test_calibration.py](tests/test_calibration.py)。

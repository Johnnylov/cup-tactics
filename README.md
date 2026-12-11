# 杯策 · CupTactics

<img src="assets/cup-tactics.png" alt="梵·醺儿同人头像" width="80">

适用于 Steam 版《酒鬼女神的酒诡》（Drunken Goddess Reflux / PUKEY GODDESS SHOT TRICK）的 Windows 桌面助手。

## 项目概述

助手显示公开酒组、已查验杯位、醉意、手牌和金币。它会根据这些信息给出锁酒或刷新、接受或更改梵诡、用牌、选杯和弃牌建议，并显示安全风险、胜率范围和专属掉牌。

洗牌后，助手用与公开信息一致的杯位排列估算概率。胜率区间覆盖梵选择不同杯位时的结果。动态酒强尚未确认时，助手显示按现有公开信息能算出的结算区间，并标出可确认安全的杯位。

选酒时，如果游戏确认手中有可用的保命牌，助手会比较用牌和刷新的费用，以及用牌后的爆醉风险。锁酒后会再确认可用手牌和杯位。

## 快速开始

1. 从 [Releases](https://github.com/Johnnylov/cup-tactics/releases/latest) 下载 `CupTactics-Windows-x64.zip`，完整解压到一个文件夹。
2. 游戏退出后，双击 `CupTactics.exe`，在窗口里点「安装游戏接口」。助手会尝试定位 Steam 游戏目录，需要手动选择时会打开目录选择窗口。
3. 安装完成后，从 Steam 启动游戏并进入酒桌。杯策会自动接入并显示建议。

Windows 包需要 Windows 10 或 11 的 64 位环境，并附带 Python 运行时与游戏接口所需的 UE4SS 4.x。看到「更新游戏接口」时，先退出游戏，再点按钮更新。若进了酒桌仍无数据，退出游戏后点「修复游戏接口」，或双击包里的 `Install-Bridge.cmd` 重新安装。如果系统阻止写入游戏目录，请检查 Steam 库的写入权限。

需要暂停桥接时，关闭游戏，把 `Binaries\Win64\ue4ss\Mods\mods.txt` 内的 `CupTactics : 1` 改为 `CupTactics : 0`，然后重新启动游戏。

从源码运行需要 Python 3.13 和 Tk。已安装 UE4SS 4.x 时，可以用 `python advisor.py --install-bridge` 安装桥接，再用 `python advisor.py` 启动。要在 Windows 重建发行包，可以运行以下命令。

```powershell
python -m pip install -r windows/requirements-build.txt
powershell -ExecutionPolicy Bypass -File windows/Build-Windows.ps1 -OutputDirectory .\dist
```

## 项目结构

```text
advisor.py               桌面窗口与本地状态读取
advisor_policy.py        选酒、出牌、选杯与弃牌评分
advisor_reference.py     梵诡、牌名和掉牌目录
install_bridge.py        Steam 路径查找和桥接安装
bridge/                  只读游戏桥接及载入模板
assets/                  原创程序图标
windows/                 Windows 安装入口和打包脚本
THIRD_PARTY_NOTICES.txt  第三方许可和来源
```

### 隐私与安全

运行时，桌面助手与桥接仅通过 `%LOCALAPPDATA%\CupTactics` 下的本地文件交换数据。对局记录有容量上限，保留近期局面和建议，供本机排查。助手不上传对局记录，也不发送遥测。

桥接用公开酒组、玩家已看到的手牌和已揭晓的杯位计算建议。隐藏杯位的酒强不读取。游戏里的操作由玩家本人完成。

## 许可与免责声明

规则和弃牌权重参考 [RainsOver 的 PukeyOverlay](https://github.com/RainsOver/pukey-goddess-shot-trick-overlay)，适用的 MIT 许可见 `THIRD_PARTY_NOTICES.txt`。Windows 包附带 [UE4SS 4.0.0](https://github.com/UE4SS-RE/RE-UE4SS/releases/tag/v4.0.0) 及运行库的许可，见包里的 `licenses/`。项目其他部分的再分发权限以权利人授权为准。

本项目是《酒鬼女神的酒诡》的非官方同人工具，与游戏开发商和发行商无隶属关系。图标为参考梵·醺儿角色设定重新绘制的同人头像。建议基于当前读取到的公开信息，实际结算以游戏为准。游戏更新可能影响桥接兼容性。 [发行商同人指引](https://alliance-arts.co.jp/zh-CN/news-detail/2795/)

### 使用限制

仅用于本人有权运行的本地单机游戏。使用时遵守游戏和平台条款。请勿用本项目读取玩家不可见的杯位、修改存档或代替玩家执行操作。

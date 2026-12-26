# DeskFolder · 把手机文件夹搬上 Windows 桌面

常用的应用，点一下就打开。偶尔用的软件，收进同一个文件夹，滚轮一翻就能找到。

**Windows 10 / 11 · x64 · 免安装 · 中文界面**

[下载 Windows 版](https://github.com/2601749472-cmyk/DeskFolder/releases/latest) · [使用说明](docs/使用说明.txt) · [反馈问题](https://github.com/2601749472-cmyk/DeskFolder/issues)

![桌面上的九宫格和横排快捷栏](docs/desktop.jpg)

## 第一次使用

1. 在 Releases 的 Assets 中下载 **DeskFolder-v4.0-Windows-x64.zip**。GitHub 自动生成的 Source code 是给开发者看的源码。
2. 完整解压，保留 `musicwidget` 子目录，双击 `PC桌面安卓风格文件夹.exe`。
3. 把一个桌面快捷方式拖到「我的文件夹」。想再分一组，右键任务栏通知区域的程序图标，选择「新建文件夹」。

> **拖入会移动实际文件。** 建议先用快捷方式试用。删除快捷方式不会卸载软件，删除真实文件会影响原文件。当前版本未做数字签名。

## 鼠标怎么用

| 想做什么 | 操作 |
| --- | --- |
| 打开应用 | 直接左键点击小文件夹里的图标 |
| 展开或收起 | 点图标间的空白，或按鼠标中键展开。点外部或按 Esc 收起 |
| 翻页 | 在卡片上滚动滚轮 |
| 移动卡片 | 按住空白处拖动，靠近其他卡片自动吸附 |
| 调整大小 | 按住右下角约 0.3 秒再拖动，最大 6×6，也可以拉成一行或一列 |
| 整理图标 | 展开后长按图标约 0.4 秒，拖到另一个图标上交换，或拖到桌面和其他文件夹 |

展开时会优先寻找桌面空位。空间不足时，暂时借用周围的区域，收起后恢复。

## 两个可选小组件

- **备忘录**　从托盘菜单开启，输入待办后按回车，勾选完成的事项。
- **音乐卡片**　右键卡片选择「连接音乐软件」，先在播放器播放一首歌。播放控制依赖 Windows 系统媒体会话，退出后能否续播取决于播放器。

## 备份和更新

退出主程序和音乐组件，备份整个 `%LOCALAPPDATA%\DeskFolder`。其中 `Folders` 保存了拖入的实际文件。更新时将新版完整解压到新目录。卸载前先把要保留的文件移回桌面并取消开机启动。

## 从源码运行

开发环境为 Windows x64 和 Python 3.13。在仓库根目录打开 PowerShell 执行以下命令。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe deskfolder/main.py
```

主程序、布局、备忘录和文件管理在 `deskfolder/`，独立音乐组件在 `musicwidget/widget.py`。源码运行与免安装版共用数据目录，请先退出正在运行的版本。

### 测试与打包

```powershell
.\.venv\Scripts\python.exe deskfolder/test_desktop.py
.\.venv\Scripts\python.exe -m pip install pyinstaller==6.22.3
.\.venv\Scripts\python.exe -m PyInstaller --distpath dist deskfolder/PC桌面安卓风格文件夹.spec
.\.venv\Scripts\python.exe -m PyInstaller --distpath dist/musicwidget musicwidget/音乐小部件.spec
```

两个程序都生成后，将 `docs/使用说明.txt` 复制到 `dist`，保留目录结构一起分发。

反馈问题时请附上 Windows 版本、显示缩放比例和复现步骤。截图前请遮住私人文件名和待办内容。

## 许可证

项目源码采用 [GNU GPL v3.0](LICENSE)。第三方依赖、截图中的应用图标和商标归各自权利人所有。

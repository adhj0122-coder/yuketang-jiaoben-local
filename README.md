# 雨课堂刷课助手 · 本地化修复版

[![License: GPL-3.0](https://img.shields.io/badge/License-GPL--3.0-blue.svg)](LICENSE)

基于 [Niuwh/yuketang-jiaoben](https://github.com/Niuwh/yuketang-jiaoben)（作者：风之子）v3.1.3 的修改版。
原脚本头声明 `@license GPL3`，本修改版同样以 GPL-3.0 发布。

面向雨课堂**新版**界面（`pro/lms` 目录 + `ai-workspace/lms-graph` 播放/习题），在广东财经大学「广财慕课」上实测。

## 文件

| 文件 | 说明 |
|---|---|
| `yuketang.local.js` | **成品**，直接粘进 Tampermonkey（篡改猴） |
| `build_localize.py` | 构建脚本：读 `yuketang-src/yuketang.js` + `lib/html2canvas.min.js`，按顺序打补丁生成成品（每处补丁带断言） |
| `yuketang-src/yuketang.js` | 上游原始脚本 v3.1.3（未改动） |
| `lib/html2canvas.min.js` | 内联用的 html2canvas 1.4.1（MIT） |

## 安装

1. 浏览器安装 Tampermonkey（篡改猴）
2. 新建脚本 → 粘贴 `yuketang.local.js` 全文 → `Ctrl+S`
3. 打开广财慕课 → 课程目录页 → 面板点「开始刷课」

## 配置（以 DeepSeek 为例）

面板「脚本设置」里填：

- API URL：`https://api.deepseek.com/chat/completions`
- API KEY：自己的
- Model Name：`deepseek-flash`
- API Format：OpenAI Format (Chat Completions)

「自动答题」需手动勾上；OCR 默认开（本地 tesseract，首次需联网下载语言包），也可关掉走截图直传多模态模型。

## 重新生成

```powershell
python build_localize.py
node --check yuketang.local.js
```

依赖：Python 3、Node.js（仅用于语法检查），以及 `lib/html2canvas.min.js`（已附带）。

## 主要改动（相对上游 v3.1.3）

- 内联 html2canvas（去掉 cdnjs 外链）；删掉把 API Key 打印到控制台的日志；DeepSeek 端点关闭 thinking
- 播放器：`getDDL` 等待加超时兜底；时间格式解析放宽；`ended` 监听跟随元素更换；`<video>` 被移除后判定完成
- 目录页（pro/lms）：等列表渲染后再扫；按 `.leaf-detail` 的 `.progress-time` 状态跳过已完成
- 跨标签页交接：改用 localStorage 广播，不再依赖 `window.opener`；目录页监听 `storage` 事件自动 reload
- 答题：选完直接提交；提交后按题号判断是否切换（没切就点下一题）；同一题不重复作答
- 习题处理完自动顺着 ai-workspace 左侧课程列表继续下一个任务点
- 页面右上角显示「已完成」的任务点直接跳过，不再重看
- 各补丁的具体说明见 `build_localize.py` 内注释

## 许可证

本项目以 [GNU General Public License v3.0](LICENSE) 开源。

- `yuketang-src/yuketang.js`：基于 [Niuwh/yuketang-jiaoben](https://github.com/Niuwh/yuketang-jiaoben)（作者：风之子），版权归原作者所有
- `lib/html2canvas.min.js`：MIT License
- 其余修改：同样以 GPL-3.0 发布

欢迎 Issue / PR。

## 免责声明

仅供学习、研究使用。使用本脚本可能违反学校规定或平台使用条款，风险自负。

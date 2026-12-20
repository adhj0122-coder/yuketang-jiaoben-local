#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 yuketang.js 的 html2canvas 外链改成本地内联，生成 yuketang.local.js。

原脚本头部有两条 @require 指向 cdnjs / unpkg，装机时要联网拉库。
Tampermonkey 的 @require file:// 在 Chrome 上很不可靠（需要「允许访问文件网址」
甚至「在所有网站上运行」权限，仍常报「禁止URL」），所以这里直接把库内联进脚本，
装完即为零外链、可离线运行。

tesseract.js 保留原来的 @require：它只是壳，运行时还要去 CDN 拉 worker / wasm /
chi_sim 语言包（约 20MB），内联没意义。保留的好处是联网时 OCR 答题照常可用；
若 unpkg 被墙，Tampermonkey 只会记一条 require 失败，脚本仍会执行，脚本里
第 1521 行的 typeof Tesseract 判空会兜住，只是 OCR 路径降级。

另外打两个补丁：
  1. 删掉把 API Key 打印进控制台的 console.log（原第 1690/1691 行）
  2. 在 deepseek.com 端点下注入 thinking=disabled，关掉默认开启的思考模式
"""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "yuketang-src" / "yuketang.js"
LIB = ROOT / "lib" / "html2canvas.min.js"
OUT = ROOT / "yuketang.local.js"

MARK = "// ==/UserScript=="

src = SRC.read_text(encoding="utf-8")
h2c = LIB.read_text(encoding="utf-8")

# --- 切分 usermeta 头 / 正文 ---
i = src.index(MARK)
nl = src.index("\n", i) + 1
header, body = src[:nl], src[nl:]

header_lines = header.splitlines(keepends=True)
require_lines = [ln for ln in header_lines if ln.lstrip().startswith("// @require")]
assert len(require_lines) == 2, f"预期 2 条 @require，实际 {len(require_lines)}"

# 只砍 html2canvas 那一条，tesseract 保留（仅 OCR 用，失败可降级）
dropped = [ln for ln in require_lines if "html2canvas" in ln]
assert len(dropped) == 1, "未找到 html2canvas 的 @require"
kept = [ln for ln in header_lines if ln not in dropped]

# 在 ==/UserScript== 之前插入说明
note = [
    "// @note         本地化版：html2canvas 已内联，不再依赖 cdnjs\n",
    "// @note         tesseract.js 仍走 unpkg，仅 OCR 答题用；被墙则自动降级\n",
]
out_header = "".join(kept[:-1]) + "".join(note) + kept[-1]

assert "(() => {" in body, "正文结构异常，未找到 IIFE 入口"
assert "html2canvas(element" in body, "正文里未找到 html2canvas 调用点"

# ---------------- 补丁 1：不再把 API Key 打印到控制台 ----------------
# 原文 console.log('[AI请求] Headers:', headers) 会把 Authorization: Bearer sk-xxx 打进 F12 控制台
LEAK_MARKS = ("console.log('[AI请求] Headers:'", "console.log('[AI请求] Body:'")
lines = body.splitlines(keepends=True)
kept_lines = [ln for ln in lines if not any(m in ln for m in LEAK_MARKS)]
assert len(lines) - len(kept_lines) == 2, f"预期删 2 行，实际删 {len(lines) - len(kept_lines)} 行"
body = "".join(kept_lines)
assert body.count("console.log('[AI请求] URL:'") == 1, "URL 调试日志被误删"


def insert_after(src: str, anchor_stripped: str, new_text: str) -> str:
    """在 strip() 后等于 anchor_stripped 的那一行之后插入一行（沿用该行缩进）。

    若锚点行本身没有以逗号结尾，先补一个逗号：原来的 `temperature: 0.1` 是对象最后一个
    属性、没有尾逗号，直接插入 spread 会变成 `0.1 ...(...)` 语法错误。
    """
    lines = src.splitlines(keepends=True)
    hits = [i for i, ln in enumerate(lines) if ln.strip() == anchor_stripped]
    assert len(hits) == 1, f"锚点 {anchor_stripped!r} 命中 {len(hits)} 次，应为 1 次"
    i = hits[0]
    body_txt = lines[i].rstrip("\r\n")
    eol = lines[i][len(body_txt):]
    if not body_txt.rstrip().endswith(","):
        lines[i] = body_txt.rstrip() + "," + eol
    indent = lines[i][: len(lines[i]) - len(lines[i].lstrip())]
    lines.insert(i + 1, indent + new_text + "\n")
    return "".join(lines)


# ---------------- 补丁 2：DeepSeek 关闭思考模式 ----------------
# DeepSeek 思考模式默认打开且 effort=high，答案只要一个字母，
# 开着只会让每题多等十几秒、并多付思维链的 token。仅在 deepseek 端点下注入。
DS_THINKING = "...(API_URL.includes('deepseek.com') ? { thinking: { type: 'disabled' } } : {}),"

body = insert_after(body, "temperature: 0.1", DS_THINKING)      # OpenAI 分支
body = insert_after(body, "max_tokens: 1024,", DS_THINKING)     # Anthropic 分支
assert body.count("thinking: { type: 'disabled' }") == 2, "补丁 2 注入次数不对"


def replace_once(src: str, old: str, new: str, label: str) -> str:
    n = src.count(old)
    assert n == 1, f"{label}：原文命中 {n} 次，应为 1 次"
    return src.replace(old, new, 1)


# ---------------- 补丁 3：getDDL 的无限等待 ----------------
# 原实现：duration 不是有限值时 await 一个一次性 loadedmetadata 事件。
# 但脚本接管时视频往往已经在播，loadedmetadata 早就触发过了 → 该监听永不触发，
# 函数永远不返回。上层 handleMedia/handleVideo 因此卡死：播放器已在 2.5 倍速跑完，
# 面板却停在「已接管播放器」，不报错、不跳下一节。加 5 秒超时 + fallback 兜底。
OLD_DDL = """      let duration = Number(element.duration);
      if (!Number.isFinite(duration) || duration <= 0) {
        await new Promise(resolve => element.addEventListener('loadedmetadata', resolve, { once: true }));
        duration = Number(element.duration);
      }
"""
NEW_DDL = """      let duration = Number(element.duration);
      if (!Number.isFinite(duration) || duration <= 0) {
        // [补丁] loadedmetadata 可能早已触发，单纯等这个一次性事件会永久挂起
        await Promise.race([
          new Promise(resolve => element.addEventListener('loadedmetadata', resolve, { once: true })),
          new Promise(resolve => setTimeout(resolve, 5000)),
        ]);
        duration = Number(element.duration);
      }
      // [补丁] 仍然拿不到时长就退回 fallback，绝不把 NaN 传给上层
      if (!Number.isFinite(duration) || duration <= 0) return fallback;
"""
body = replace_once(body, OLD_DDL, NEW_DDL, "补丁 3 getDDL")

# ---------------- 补丁 4：完成判定的时间解析 ----------------
# 原实现按 ' / ' 硬切，各家播放器分隔符可能是 '/' 且前后不带空格，切不开就永远判不了完成。
OLD_DONE = """      const display = document.querySelector('.xt_video_player_current_time_display')?.innerText?.trim() || '';
      const [current, total] = display.split(' / ').map(text => text?.trim());
      return Boolean(playedDelta >= minPlayedDelta && current && total && current === total);
"""
NEW_DONE = """      const display = document.querySelector('.xt_video_player_current_time_display')?.innerText?.trim() || '';
      // [补丁] 用正则兼容 "00:03:24 / 00:03:24" 与 "00:03:24/00:03:24" 两种写法
      const hm = display.match(/(\\d{1,3}:\\d{2}(?::\\d{2})?)\\s*[/／]\\s*(\\d{1,3}:\\d{2}(?::\\d{2})?)/);
      return Boolean(playedDelta >= minPlayedDelta && hm && hm[1] === hm[2]);
"""
body = replace_once(body, OLD_DONE, NEW_DONE, "补丁 4 isPlayerDone")

# ---------------- 补丁 7：<video> 被播放器摘掉后仍能判定完成 ----------------
# 广财 ai-workspace 这套播放器在任务点完成后会把 <video> 从 DOM 里移除，
# 于是 media.ended / duration-currentTime 都停在旧值上，isPlayerDone 永远 false。
# 判定条件收紧成：元素已断开 + 页面上一个媒体元素都不剩 + 已经真的播过一段。
OLD_ENDED = "      if (media?.ended) return true;\n"
NEW_ENDED = """      if (media?.ended) return true;
      // [补丁] 播放器结束时会把 <video> 摘掉：元素已断开且页面无其它媒体 → 视为完成
      if (!media.isConnected && !document.querySelector('video,audio') && playedDelta >= minPlayedDelta) return true;
"""
body = replace_once(body, OLD_ENDED, NEW_ENDED, "补丁 7 元素摘除兜底")

# ---------------- 补丁 8：pro/lms 旧版只点一次、且索引不前进 ----------------
# ProOldRunner 的注释就写着「仅做转发」：点开一个条目就结束。而且点完不推进
# pro_lms_classCount，于是 returnToSource 把目录页重新加载后，它又点回同一条，
# 表现为「回到目录页以后不再往下走」。这里补上自增和到头收工。
OLD_PROOLD = """    run() {
      panel.log('准备打开新标签页...');
      const leafDetail = document.querySelectorAll('.leaf-detail');
      let classCount = Store.getProClassCount() - 1;
      while (leafDetail[classCount] && !leafDetail[classCount].firstChild.querySelector('i').className.includes('shipin')) {
        classCount++;
        Store.setProClassCount(classCount + 1);
        panel.log('课程不属于视频，已跳过');
      }
      leafDetail[classCount]?.click();
    }
"""
NEW_PROOLD = """    // [补丁] 目录页驱动逻辑：每次从第一条开始扫，找第一个「未完成的视频」就点。
    // 不用游标，所以前面漏掉的会被重新捡起来；状态按 classroomId 隔离，换课程天然从头。
    keyFor(suffix) {
      const id = Utils.getCurrentClassroomId() || location.pathname.replace(/[^\\w-]/g, '_') || 'unknown';
      return `ykt_pro_${suffix}_${id}`;
    }

    finishAll() {
      panel.log('没有更多需要刷的视频了 🎉');
      try { localStorage.removeItem(this.keyFor('last')); } catch (_) { }
      try { localStorage.removeItem(this.keyFor('fail')); } catch (_) { }
      localStorage.removeItem(Config.storageKeys.proClassCount);
      Store.clearPendingAutoStart();
      panel.resetStartButton('刷完啦~');
    }

    stopWith(context) {
      panel.log(`⛔ ${context}`);
      try { localStorage.removeItem(this.keyFor('last')); } catch (_) { }
      try { localStorage.removeItem(this.keyFor('fail')); } catch (_) { }
      Store.clearPendingAutoStart();
      panel.resetStartButton('已停止');
    }

    async run() {
      panel.log('准备打开新标签页...');
      const ready = await Utils.poll(
        () => document.querySelectorAll('.leaf-detail').length > 0,
        { interval: 500, timeout: 20000 }
      );
      const rows = document.querySelectorAll('.leaf-detail');
      if (!ready || !rows.length) {
        panel.log('等不到课程列表（20s），确认页面加载好后点[开始刷课]');
        panel.resetStartButton('开始刷课');
        return;
      }

      const statusOf = el => (el.querySelector('.progress-time')?.innerText || '').replace(/\\s+/g, ' ');
      const isDone = text => /已完成|已读|100%/.test(text);
      const isVideo = el => (el.querySelector('i')?.className || '').includes('shipin');

      const lastKey = this.keyFor('last');
      const failKey = this.keyFor('fail');
      const rawLast = localStorage.getItem(lastKey);
      localStorage.removeItem(lastKey);

      // 上一轮点过的那条如果这次还没完成：重试一次；连续两次失败就停下并报出是哪一条。
      // 绝不能静默跳过——任何一次播放小故障都会被当成「这条不刷了」，一路跳完整门课。
      if (rawLast !== null) {
        const last = Number(rawLast);
        if (Number.isInteger(last) && rows[last] && isVideo(rows[last]) && !isDone(statusOf(rows[last]))) {
          const tries = Number(localStorage.getItem(failKey) || 0);
          if (tries >= 1) {
            this.stopWith(`第 ${last + 1} 条连续两次没刷成，已停止。请手动点开这一条，确认视频能否正常播放。`);
            return;
          }
          localStorage.setItem(failKey, String(tries + 1));
          localStorage.setItem(lastKey, String(last));
          panel.log(`第 ${last + 1} 条上轮没刷成，重试一次`);
          rows[last].click();
          return;
        }
        localStorage.removeItem(failKey);
      }

      let target = -1;
      for (let i = 0; i < rows.length; i++) {
        if (!isVideo(rows[i])) continue;
        if (isDone(statusOf(rows[i]))) continue;
        target = i;
        break;
      }
      if (target < 0) {
        this.finishAll();
        return;
      }
      localStorage.setItem(lastKey, String(target));
      panel.log(`点击第 ${target + 1}/${rows.length} 条`);
      rows[target].click();
    }
"""

body = replace_once(body, OLD_PROOLD, NEW_PROOLD, "补丁 8 ProOldRunner 推进索引")

# ---------------- 补丁 10：播放完成后的「交还目录页」改成 localStorage 广播 ----------------
# 原实现靠 window.opener 控制目录页：sourceWindow.location.href = returnUrl + focus()。
# 问题有两个：① 目录页本来就在 returnUrl 上，同址赋值不导航，boot() 不会重跑；
# ② opener 在 noopener / 弹窗中转的情况下可能是 null，整段逻辑直接不执行。
# 结果都是「视频刷完、目录页回到前台、然后再也没有下一步」。
# 改成广播：播放页写 localStorage，目录页监听 storage 事件自行 reload。
OLD_RETURN = """      // 取回打开本页的课程目录窗口（跨域 opener 不可用）
      let sourceWindow = null;
      try {
        if (window.opener && !window.opener.closed && window.opener.location.origin === location.origin) {
          sourceWindow = window.opener;
        }
      } catch (_) { }
      if (sourceWindow) {
        try {
          sourceWindow.location.href = returnUrl;
          sourceWindow.focus();
          window.close();
          return true;
        } catch (e) {
          console.error("跳转父窗口异常", e);
        }
      }
"""
NEW_RETURN = """      // [补丁] 不再依赖 window.opener：播放页写一个时间戳，目录页监听 storage 事件自己刷新
      try {
        localStorage.setItem('ykt_handoff_done', String(Date.now()));
        panel.log('已发出交还信号 ykt_handoff_done');
      } catch (_) { }
      try { window.close(); } catch (_) { }
      return true;
"""
body = replace_once(body, OLD_RETURN, NEW_RETURN, "补丁 10 交还目录页改广播")

# ---------------- 补丁 12：目录页监听广播，自己 reload 续跑 ----------------
OLD_BOOT = """      panel.setStartHandler(start);
      panel.setStopHandler(stopBrushing);
"""
NEW_BOOT = """      panel.setStartHandler(start);
      panel.setStopHandler(stopBrushing);
      // [补丁] 播放页刷完会写 ykt_handoff_done，这里收到就刷新自己，
      // 让 boot() 重跑一遍、自动续跑去点下一条。storage 事件只在“别的标签页”写入时触发。
      window.addEventListener('storage', event => {
        if (event.key !== 'ykt_handoff_done' || !event.newValue) return;
        if (Session.isStopped()) return;
        panel.log('收到播放完成信号，刷新目录页继续');
        location.reload();
      });
"""
body = replace_once(body, OLD_BOOT, NEW_BOOT, "补丁 12 storage 广播监听")

# ---------------- 补丁 13：把播放页日志转发到目录页面板（调试用） ----------------
# 播放页（/ai-workspace/）每打一行日志就追加进 localStorage 环形缓冲；
# 目录页启动时把它打印出来并清空。这样截一张目录页的图，就能看到跨标签的完整链路，
# 不用再切到播放页去翻控制台。
OLD_BOOT_LOG = """      panel = createPanel();
      panel.log(`雨课堂刷课助手 v${Config.version} 已加载`);
"""
NEW_BOOT_LOG = """      panel = createPanel();
      // [补丁] 播放页日志转发：播放页写缓冲，目录页启动时打印并清空
      const isVideoPage = location.pathname.includes('/ai-workspace/');
      const rawLog = panel.log.bind(panel);
      panel.log = (...args) => {
        rawLog(...args);
        if (!isVideoPage) return;
        try {
          const text = args.map(a => String(a)).join(' ');
          const buf = Utils.safeJSONParse(localStorage.getItem('ykt_video_log'), []) || [];
          buf.push(`${new Date().toLocaleTimeString()} ${text}`.slice(0, 300));
          localStorage.setItem('ykt_video_log', JSON.stringify(buf.slice(-60)));
        } catch (_) { }
      };
      if (!isVideoPage) {
        try {
          const buf = Utils.safeJSONParse(localStorage.getItem('ykt_video_log'), []) || [];
          if (buf.length) {
            rawLog(`—— 播放页最近 ${buf.length} 条日志 ——`);
            buf.forEach(line => rawLog(`[视频页] ${line}`));
            rawLog('—— 播放页日志结束 ——');
            localStorage.removeItem('ykt_video_log');
          }
        } catch (_) { }
      }
      panel.log(`雨课堂刷课助手 v${Config.version} 已加载`);
"""
body = replace_once(body, OLD_BOOT_LOG, NEW_BOOT_LOG, "补丁 13 播放页日志转发")

# ---------------- 补丁 14：不再自动提交作业 ----------------
# 广财的作业是「整卷提交」，而且只有 2 次机会。原逻辑每答完一题就把页面上的
# 「提交」按钮点一次 → 整卷被提交一次；第二题再点 → 第二次；第三题再点 → 超限报错。
# 表现就是「只能打两次，每次答案出来后又提交一次，然后崩溃跳过」。
# 改成：只填答案，提交交给人工。
OLD_SUBMIT = """      panel.log('正在提交...');
      await Utils.humanClick(submitBtn);
      return { selected: true, submitted: true, fingerprint };
"""
NEW_SUBMIT = """      // [补丁] 选完直接点提交，并处理随后弹出的确认框
      panel.log('正在提交本题...');
      await Utils.humanClick(submitBtn);
      await Utils.sleep(600);
      if (AiWorkspace.confirmSubmitDialog()) panel.log('已确认提交弹窗');
      await Utils.sleep(600);
      return { selected: true, submitted: true, fingerprint };
"""
body = replace_once(body, OLD_SUBMIT, NEW_SUBMIT, "补丁 14 选完直接提交")

# ---------------- 补丁 21：剩余提交次数为 0 立刻停 ----------------
OLD_EXERCISE_HEAD = """    async handleExercise(route) {
      const featureFlags = Store.getFeatureConf();
"""
NEW_EXERCISE_HEAD = """    async handleExercise(route) {
      // [补丁] 页面上显示剩余提交次数为 0 就别再答了，免得一直空转识别
      if (/剩余\\s*0\\s*次|次数已用完|已无提交机会/.test(document.body.innerText || '')) {
        panel.log('⚠️ 本作业提交次数已用完，停止答题');
        return true;
      }
      const featureFlags = Store.getFeatureConf();
"""
body = replace_once(body, OLD_EXERCISE_HEAD, NEW_EXERCISE_HEAD, "补丁 21 次数用完停手")

# ---------------- 补丁 22：指纹要剥掉「本题得分」等结果文案 ----------------
# 提交后页面会显示「本题得分: 0」「正确答案: B」这类结果块。原指纹只剥了「正确答案」，
# 没剥「本题得分」，于是指纹变了 → waitNextQuestion 误以为「已自动切到下一题」→ 回到循环
# 又对着同一题再答再交 → 把提交次数烧光。剥掉后 waitNextQuestion 才会返回 false，
# 走「补点下一题」的分支。
OLD_FP = """        .replace(/已提交|已作答|已完成|回答正确|回答错误/g, '')
        .replace(/(?:正确答案|你的答案)[：:]?\\s*[A-Fa-f、,，\\s]*/g, '')
        .trim();
"""
NEW_FP = """        .replace(/已提交|已作答|已完成|回答正确|回答错误/g, '')
        .replace(/(?:正确答案|你的答案)[：:]?\\s*[A-Fa-f、,，\\s]*/g, '')
        // [补丁] 剥掉「本题得分: 0」这类结果文案，否则会被误判成切了题
        .replace(/本题得分[：:]?\\s*\\d+(?:\\.\\d+)?\\s*分?/g, '')
        .trim();
"""
body = replace_once(body, OLD_FP, NEW_FP, "补丁 22 指纹剥掉得分文案")

# ---------------- 补丁 23：换题基线要用「答题前」的指纹 ----------------
# result.fingerprint 是点完选项后取的（点选项本身会改变题干文本）；提交后页面文本又回到
# 答题前的样子（得分/正确答案被补丁 22 剥掉）→ 拿 result.fingerprint 当基线比，就会
# 误判成「已自动切换到下一题」→ 回到循环又撞上 processed 判定 → 报「题目内容未再变化」。
OLD_BASELINE = "        const baseline = result.fingerprint || fingerprint;\n"
NEW_BASELINE = """        // [补丁] 用答题前（点选项之前）的指纹做基线，别用 result.fingerprint（那是点完选项后取的）
        const baseline = fingerprint;
"""
body = replace_once(body, OLD_BASELINE, NEW_BASELINE, "补丁 23 换题基线改用答题前指纹")

# ---------------- 补丁 25：题号变了但题干还没渲染完 → 别急着判「未再变化」 ----------------
# 「已到下一题」之后立刻回循环读指纹：此时题号已切换但题干还是上一题的 →
# processed.has(fingerprint) 命中 → 直接「题目内容未再变化，作业处理结束」，新的一题就不答了。
# 改成：命中时先等最多 5 秒，看题干会不会换；换了就继续，真没换才收工。
OLD_PROCESSED = """        if (processed.has(fingerprint)) {
          panel.log('题目内容未再变化，作业处理结束');
          break;
        }
"""
NEW_PROCESSED = """        // [补丁] 去重改按「当前激活题号」来，不再用题干指纹：
        // 多选题/结果文案下指纹可能和以前做过的题一样，或者一直不变 → 被误判成「已经做过」。
        {
          const tabsNow = AiWorkspace.getExerciseQuestionTabs(currentRoot);
          let activeNow = tabsNow.findIndex(tab => /active|current|selected|is-active/.test(tab.className));
          if (activeNow < 0) {
            // [补丁] 刚切题时 active 状态可能还没渲染出来 → 等它出现，别拿旧 currentIndex 判重后直接退出
            await Utils.poll(() => {
              const ts2 = AiWorkspace.getExerciseQuestionTabs(AiWorkspace.getExerciseContainer());
              const idx2 = ts2.findIndex(tab => /active|current|selected|is-active/.test(tab.className));
              if (idx2 >= 0) activeNow = idx2;
              return idx2 >= 0;
            }, { interval: 200, timeout: 2000 });
          }
          if (activeNow >= 0) currentIndex = activeNow;
          if (processedIdx.has(currentIndex)) {
            panel.log(`第 ${currentIndex + 1} 题已经做过，作业处理结束`);
            break;
          }
        }
"""
body = replace_once(body, OLD_PROCESSED, NEW_PROCESSED, "补丁 25 按题号去重")

# ---------------- 补丁 26：按题号去重的集合 ----------------
OLD_PROCESSED_DECL = "      const processed = new Set();\n"
NEW_PROCESSED_DECL = "      const processed = new Set();\n      const processedIdx = new Set();   // [补丁] 按题号去重\n"
body = replace_once(body, OLD_PROCESSED_DECL, NEW_PROCESSED_DECL, "补丁 26 processedIdx 声明")

OLD_PROCESSED_ADD = "        processed.add(fingerprint);\n"
NEW_PROCESSED_ADD = "        processed.add(fingerprint);\n        processedIdx.add(currentIndex);\n"
body = replace_once(body, OLD_PROCESSED_ADD, NEW_PROCESSED_ADD, "补丁 26 processedIdx 添加")

# ---------------- 补丁 28：找当前条目更稳，找不到就别从头开始 ----------------
# autoSelect 里原本用 firstChild.classList.contains('is-active') 找当前条目。
# is-active 不在 firstChild 上（比如 .leaf-item.is-active 在更里面）时 → -1 →
# handleNext(0) → 点回第一条 → 把已经看完的视频又重看一遍。
OLD_ACTIVE_IDX = """        this.source = document.querySelectorAll('.nav-item-leaf-box'); // ai-workspace 课程列表
        this.activateIndex = Array.from(this.source).findIndex(el => el.firstChild.classList.contains("is-active")) // 现在正在刷第几个（从0开始）
        await this.handleNext(this.activateIndex + 1)
"""
NEW_ACTIVE_IDX = """        this.source = document.querySelectorAll('.nav-item-leaf-box'); // ai-workspace 课程列表
        // [补丁] 找当前激活的条目：is-active 不一定挂在 firstChild 上（.leaf-item.is-active 可能在更深一层）。
        // 找不到就会是 -1 → handleNext(0) → 从第一条开始 → 把看过的视频又重看一遍。
        this.activateIndex = Array.from(this.source).findIndex(el =>
          el.classList?.contains('is-active')
          || el.firstChild?.classList?.contains('is-active')
          || Boolean(el.querySelector('.is-active')));
        if (this.activateIndex < 0) {
          const activeTitle = AiWorkspace.getActiveLeafTitle();
          if (activeTitle) {
            this.activateIndex = Array.from(this.source).findIndex(el =>
              (el.innerText || '').replace(/\\s+/g, ' ').trim().includes(activeTitle));
          }
        }
        if (this.activateIndex < 0) {
          panel.log('找不到当前所在的课程条目，已停止（避免从头重刷）');
          return;
        }
        await this.handleNext(this.activateIndex + 1)
"""
body = replace_once(body, OLD_ACTIVE_IDX, NEW_ACTIVE_IDX, "补丁 28 找当前条目更稳")


# ---------------- 补丁 15：不提交时逐题切页继续填 ----------------
OLD_SKIP_BRANCH = """        if (result.skipped) {
          // 当前题已完成或不是可作答题型：单击一次下一道未作答题号继续
"""
NEW_SKIP_BRANCH = """        if (!result.skipped && !result.aiFailed) {
          // [补丁] 填完当前题切下一题；全部填完统一提交一次（整卷只有一次提交，不是每题一次）
          const questionChanged = async (timeout = 4000) => Utils.poll(() => {
            const fp2 = AiWorkspace.getExerciseFingerprint(AiWorkspace.getExerciseContainer());
            return Boolean(fp2) && fp2 !== baseline;
          }, { interval: 300, timeout });
          const nextTab = tabs[currentIndex + 1];
          if (nextTab) {
            panel.log('已填好当前题，切到下一题继续');
            await Utils.humanClick(nextTab);
            // [补丁] 等题目真的换掉；原来只 sleep 800ms，页面慢一点就被当成「题目未变化」退出
            let changed = await questionChanged();
            if (!changed) {
              const nextBtn = [...document.querySelectorAll('button, .el-button, [role="button"]')]
                .find(b => /^下一题$/.test(AiWorkspace.normalizeText(b.innerText || '')) && b.offsetParent !== null);
              if (nextBtn) {
                panel.log('点题号没换题，改点「下一题」按钮');
                await Utils.humanClick(nextBtn);
                changed = await questionChanged();
              } else {
                panel.log('⚠️ 点题号后题目没变，页面可能要求先把当前题答完');
              }
            }
            if (changed) continue;
            panel.log('切不到下一题，已停止（先看看当前题有没有被页面认作已作答）');
            break;
          }
          // 所有题目都填完了 → 整卷提交一次
          const submitBtn = [...document.querySelectorAll('button, .el-button, [role="button"]')]
            .find(b => /提交/.test(AiWorkspace.normalizeText(b.innerText || '')) && b.offsetParent !== null
              && !b.disabled && !/is-disabled|is-loading/.test(b.className || ''));
          if (submitBtn) {
            panel.log('所有题目已填好，点击提交（整卷只提交这一次）');
            await Utils.humanClick(submitBtn);
            await Utils.sleep(800);
            AiWorkspace.confirmSubmitDialog();
            await Utils.sleep(1000);
            panel.log('已点击提交并处理确认弹窗；请留意页面上的结果提示');
          } else {
            panel.log('所有题目已填好，但没找到可用的提交按钮，请手动提交');
          }
          break;
        }
        if (result.skipped) {
          // 当前题已完成或不是可作答题型：单击一次下一道未作答题号继续
"""
body = replace_once(body, OLD_SKIP_BRANCH, NEW_SKIP_BRANCH, "补丁 15 逐题切换填答")

# ---------------- 补丁 16：勾选后校验是否真的选上了 ----------------
# 雨课堂作业要求「当前题答完才允许进入下一题」。点选项如果没被页面接受（没变成 is-checked/checked），
# 题号就切不动。这里选完立刻校验，没选上就换目标（input / 内圈 / 整个选项）再点。
OLD_OPTIONS_LOOP = """      for (const idx of targetIndices) {
        const option = optionEls[idx];
        if (option) await applyOption(option, true);
      }
      const isDisabled = btn => btn.disabled || /is-disabled|is-loading/.test(btn.className || '');
"""
NEW_OPTIONS_LOOP = """      for (const idx of targetIndices) {
        const option = optionEls[idx];
        if (option) await applyOption(option, true);
      }
      // [补丁] 校验勾选是否真的生效；没生效就换目标重点，仍失败要报出来
      // [补丁] 多选：答案里的每个字母都要勾上才算选好；所以用 every 而不是 some
      let anyChecked = targetIndices.every(i => optionEls[i] && isCheckedOption(optionEls[i]));
      if (!anyChecked) {
        for (const idx of targetIndices) {
          const option = optionEls[idx];
          if (!option) continue;
          for (const el of [option.querySelector('input'), option.querySelector('.el-radio__inner, .el-checkbox__inner'), option]) {
            if (!el) continue;
            el.click();
            await Utils.sleep(200);
            if (isCheckedOption(option)) break;
          }
          if (isCheckedOption(option)) break;
        }
        anyChecked = targetIndices.every(i => optionEls[i] && isCheckedOption(optionEls[i]));
      }
      if (!anyChecked) panel.log('⚠️ 选项点完仍是未选状态，当前题可能不会被系统算作已作答');
      else panel.log('✅ 已确认选项处于选中状态');
      const isDisabled = btn => btn.disabled || /is-disabled|is-loading/.test(btn.className || '');
"""
body = replace_once(body, OLD_OPTIONS_LOOP, NEW_OPTIONS_LOOP, "补丁 16 勾选校验")

# ---------------- 补丁 18：作业前的人机验证——脚本等，人来点 ----------------
# 作业前会出现「按顺序把 1→5 连起来」的验证。这个不自动过，由用户手动完成；
# 原逻辑找作业容器只等 20 秒，人在连线的工夫它就报「未找到作业容器」退出了。
OLD_EXERCISE_WAIT = """      const ready = await Utils.poll(() => Boolean(AiWorkspace.getExerciseContainer()), { interval: 500, timeout: 20000 });
      if (Session.isStopped()) return true;
      if (!ready) {
        panel.log('未找到作业容器，停止当前轮次');
        return false;
      }

      panel.log(`开始处理作业：${AiWorkspace.getActiveLeafTitle() || route.leafId}`);
"""
NEW_EXERCISE_WAIT = """      // [补丁] 作业前可能出现人机验证（按顺序连线 1→5）。验证由人工完成，脚本在这里等它通过：
      // 原来只等 20 秒就报「未找到作业容器」退出，现在最多等 5 分钟。
      if (!AiWorkspace.getExerciseContainer()) panel.log('若出现人机验证（按顺序连线 1→5），请手动完成，脚本会等验证通过后继续');
      const ready = await Utils.poll(() => Boolean(AiWorkspace.getExerciseContainer()), { interval: 500, timeout: 300000 });
      if (Session.isStopped()) return true;
      if (!ready) {
        panel.log('等了 5 分钟作业题还没出现，停止当前轮次');
        return false;
      }

      panel.log(`开始处理作业：${AiWorkspace.getActiveLeafTitle() || route.leafId}`);
"""
body = replace_once(body, OLD_EXERCISE_WAIT, NEW_EXERCISE_WAIT, "补丁 18 等人机验证通过")

# ---------------- 补丁 19：作业处理完就停，不要自动跳去视频 ----------------
# 从 ai-workspace 页面点「开始刷课」时没有 returnUrl，run() 结束后会走 autoSelect 的
# 「页内点下一个任务点」分支 → 顺着左侧目录跳到下一个节点（常常就是视频）。
# 作业答完（或判定无可答题）后应该停下来，让用户检查/提交。
OLD_EXERCISE_BRANCH = """      } else if (route.type === 'exercise') {
        ok = await this.handleExercise(route);
      } else {
"""
NEW_EXERCISE_BRANCH = """      } else if (route.type === 'exercise') {
        ok = await this.handleExercise(route);
        // [补丁] 作业处理完不再停住：继续走 autoSelect → handleNext，顺着左侧课程列表刷下一个任务点
      } else {
"""
body = replace_once(body, OLD_EXERCISE_BRANCH, NEW_EXERCISE_BRANCH, "补丁 19 作业后继续下一任务点")

# ---------------- 补丁 29：右上角显示「已完成」就跳过这个任务点 ----------------
# 雨课堂右侧状态显示「已完成」，但点进去播放器进度条还在中间（从 00:00 开始）。
# 不判断状态就会把已经刷完的视频又从头看一遍。这里看页面顶部（top < 260）有没有
# 文字恰为「已完成」的可见元素，有就跳过，直接 autoSelect 去下一个任务点。
OLD_MEDIA_BRANCH = """      let ok = false;
      if (route.type === 'video' || route.type === 'audio') {
        ok = await this.handleMedia(route);
      } else if (route.type === 'exercise') {
"""
NEW_MEDIA_BRANCH = """      let ok = false;
      // [补丁] 页面右上角显示「已完成」→ 这个任务点已经刷过，直接跳过，别再重看一遍
      const pageDoneMark = [...document.querySelectorAll('span, div, p, em, i, b, strong, a, button')].some(el => {
        if (AiWorkspace.normalizeText(el.textContent || '') !== '已完成') return false;
        const r = el.getBoundingClientRect();
        return r.width > 0 && r.height > 0 && r.top >= 0 && r.top < 260;
      });
      if (pageDoneMark) {
        panel.log('页面右上角显示「已完成」，跳过这个任务点');
        ok = true;
      } else if (route.type === 'video' || route.type === 'audio') {
        ok = await this.handleMedia(route);
      } else if (route.type === 'exercise') {
"""
body = replace_once(body, OLD_MEDIA_BRANCH, NEW_MEDIA_BRANCH, "补丁 29 右上角已完成就跳过")

# ---------------- 补丁 20：提交后没自动切题 → 再点一次下一题 ----------------
# 原本「提交成功 → 等页面自动切到下一题」，15 秒等不到就整个停下。
# 现在提交后若停在原题（有时提交框/确认框还挡着），补点一次题号/下一题再等 6 秒。
OLD_SUBMITTED = """        if (result.submitted) {
          // 站点提交成功后会自动切到下一题：这里只等待新题加载完成，不再点任何切题按钮
          if (await this.waitNextQuestion(baseline, 15000)) {
            panel.log('页面已自动切换到下一题');
            if (activeIndex < 0 && tabs.length) currentIndex += 1;
            continue;
          }
          if (Session.isStopped()) return true;
          panel.log('提交后未检测到页面自动切题，已停止继续作答以避免重复切题');
          break;
        }
"""
NEW_SUBMITTED = """        if (result.submitted) {
          // [补丁] 提交一次就打住——绝不再对同一道题重新 OCR / 重新选 / 重新交：
          // 等最多 2.5 秒看页面会不会自己切题（答对时）；不切就点下一题；再不行找页面上的「下一题」按钮。
          const readActiveIdx = () => {
            const ts = AiWorkspace.getExerciseQuestionTabs(AiWorkspace.getExerciseContainer());
            return ts.findIndex(t => /active|current|selected|is-active/.test(t.className));
          };
          const prevIdx = activeIndex >= 0 ? activeIndex : currentIndex;
          await Utils.sleep(600);
          let moved = await Utils.poll(() => {
            AiWorkspace.confirmSubmitDialog();
            const i = readActiveIdx();
            return i >= 0 && i !== prevIdx;
          }, { interval: 300, timeout: 2500 });
          if (!moved) {
            const ts = AiWorkspace.getExerciseQuestionTabs(AiWorkspace.getExerciseContainer());
            const nxt = ts[prevIdx + 1];
            if (nxt) {
              panel.log('提交后没自动切题，点下一题');
              await Utils.humanClick(nxt);
              moved = await Utils.poll(() => {
                const i = readActiveIdx();
                return i >= 0 && i !== prevIdx;
              }, { interval: 300, timeout: 3000 });
            }
          }
          if (!moved) {
            const cands = [...document.querySelectorAll('*')].filter(el =>
              el.offsetParent !== null
              && AiWorkspace.normalizeText(el.innerText || '').includes('下一题')
              && (el.innerText || '').trim().length < 30);
            const btn = cands.sort((a, b) => (a.innerText || '').length - (b.innerText || '').length)[0];
            if (btn) {
              panel.log('点页面上的「下一题」按钮');
              await Utils.humanClick(btn);
              moved = await Utils.poll(() => {
                const i = readActiveIdx();
                return i >= 0 && i !== prevIdx;
              }, { interval: 300, timeout: 3000 });
            }
          }
          // 不管切没切走：把提交后的指纹也记进 processed —— 同一道题绝不再答第二遍
          const afterFp = AiWorkspace.getExerciseFingerprint(AiWorkspace.getExerciseContainer());
          if (afterFp) processed.add(afterFp);
          if (moved) {
            panel.log('已到下一题');
            await Utils.sleep(300);
            continue;
          }
          if (Session.isStopped()) return true;
          panel.log('提交后未能切到下一题，已停止（请手动点下一题）');
          break;
        }
"""

body = replace_once(body, OLD_SUBMITTED, NEW_SUBMITTED, "补丁 20 提交后补点下一题")

# ---------------- 补丁 5：ended 监听跟随播放器换元素 ----------------
# ended 只在第 2640 行对当时那个 <video> 绑一次；播放器换元素后新元素没人听，
# ended 永远不触发。轮询里发现元素变了就补挂一次。
OLD_REATTACH = """            const currentMedia = AiWorkspace.getMedia();
            if (currentMedia) media = currentMedia;
"""
NEW_REATTACH = """            const currentMedia = AiWorkspace.getMedia();
            if (currentMedia && currentMedia !== media) {
              // [补丁] 播放器换了元素就补挂 ended，否则事件永远等不到
              media = currentMedia;
              media.addEventListener('ended', onEnded);
            }
"""
body = replace_once(body, OLD_REATTACH, NEW_REATTACH, "补丁 5 重挂 ended")

# ---------------- 补丁 11：「清除课程进度缓存」连带清掉新的按课程状态 ----------------
OLD_CLEAR = """    ui.btnClear.onclick = () => {
      Store.removeProgress(window.parent.location.href);
      localStorage.removeItem(Config.storageKeys.proClassCount);
      Store.clearPendingAutoStart();
      log('已清除当前课程的刷课进度缓存');
    };
"""
NEW_CLEAR = """    ui.btnClear.onclick = () => {
      Store.removeProgress(window.parent.location.href);
      localStorage.removeItem(Config.storageKeys.proClassCount);
      // [补丁] 一并清掉按 classroomId 隔离的扫描状态（跳过表 / 上一轮点击位置），
      // 否则换课程或想重刷一门课时会被上一门课的记录影响
      try {
        Object.keys(localStorage)
          .filter(key => key.startsWith('ykt_pro_'))
          .forEach(key => localStorage.removeItem(key));
      } catch (_) { }
      Store.clearPendingAutoStart();
      log('已清除当前课程的刷课进度缓存');
    };
"""
body = replace_once(body, OLD_CLEAR, NEW_CLEAR, "补丁 11 清除缓存")

shim = (
    "\n/* ================== 本地内联依赖 ==================\n"
    " * html2canvas 1.4.1 (MIT) — 原 https://cdnjs.cloudflare.com/...\n"
    " * 内联原因：避免 Tampermonkey @require 的外网依赖\n"
    " * ================================================== */\n"
    f"{h2c.rstrip()}\n;\n\n"
    "/* ================== 原始脚本开始 ================== */\n"
)

OUT.write_text(out_header + shim + body, encoding="utf-8", newline="\n")

print(f"OK  {OUT}")
print(f"    source      {len(src.encode('utf-8')):>9,} bytes")
print(f"    html2canvas {len(h2c.encode('utf-8')):>9,} bytes")
print(f"    output      {OUT.stat().st_size:>9,} bytes")
print("    inlined @require:")
for ln in dropped:
    print("      x " + ln.strip())
print("    kept @require:")
for ln in require_lines:
    if "html2canvas" not in ln:
        print("      + " + ln.strip())

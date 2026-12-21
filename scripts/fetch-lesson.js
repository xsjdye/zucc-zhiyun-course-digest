/*
 * zcc-fetch-lesson.js —— 智云课堂单课时取数脚本
 *
 * 用途：把一节课的「课件帧 + 平台语音转写 + 课堂元信息」一次导出成 JSON。
 * 关键：全程在你**已登录**的浏览器里运行，凭据不出浏览器；脚本不读也不打印任何 token。
 *
 * 怎么用（不需要任何 AI 能操作浏览器）：
 *   1. 浏览器打开 https://classroom.hzcu.edu.cn/ 并确认已登录
 *   2. F12 → Console（控制台）→ 整段粘贴本文件内容 → 回车
 *   3. 执行：  zccFetch('2026-10-15', '数字媒体')
 *      限制时长：zccFetch('2026-10-15', '数字媒体', {maxSec: 900})
 *      只要转写、不要帧列表（先看内容再决定下哪几帧，省上下文）：
 *          zccFetch('2026-10-15', '数字媒体', {withFrames: false})
 *   4. 只取某一段（推荐姿势：先 withFrames:false 看转写分段，再按段补帧）：
 *          zccFetch('2026-10-15', '数字媒体', {minSec: 2400, maxSec: 4800, withFrames: true})
 *   5. 忘了哪天有课：  zccRecent()            → 列最近 14 天有课的日期
 *      （可用 {days: 30, keyword: '自媒体'} 收窄）
 *   4. 执行：  copy(await zccFetch(...))   ← 直接把结果复制到剪贴板，粘给任意 AI
 *
 * 返回值只含课程内容，不含姓名以外的隐私字段；帧图 URL 无鉴权，等同课程内容，别外发。
 */
async function zccFetch(date, keyword, opts) {
  var API = 'https://yjapi.hzcu.edu.cn';
  var TENANT = '21';
  opts = opts || {};
  var maxSec = typeof opts.maxSec === 'number' ? opts.maxSec : Infinity;
  // minSec 是「段起点」：只有先有下界，才能一次只取某一段的帧（见头部用法 3）
  var minSec = typeof opts.minSec === 'number' ? opts.minSec : 0;

  // 1) 当前用户 id —— 只在页面内解析，不返回
  var uid = '';
  try {
    var u = JSON.parse(sessionStorage.getItem('user') || '{}');
    uid = String(u.user_id || u.id || '');
  } catch (e) {}
  if (!uid) {
    var m = document.cookie.match(/(?:^|; )login_cmc_id=([^;]+)/);
    if (m) uid = decodeURIComponent(m[1]);
  }
  if (!uid) throw new Error('未识别到登录身份，请先在浏览器登录 https://classroom.hzcu.edu.cn/');

  // 2) 该日期所在周（±3 天足够覆盖）的课表
  var d = new Date(date + 'T00:00:00');
  function ymd(x) {
    return x.getFullYear() + '-' + String(x.getMonth() + 1).padStart(2, '0') + '-' + String(x.getDate()).padStart(2, '0');
  }
  var from = new Date(d.getTime() - 3 * 864e5), to = new Date(d.getTime() + 3 * 864e5);
  var sch = await (await fetch(API + '/courseapi/v2/schedule/get-week-schedules?user_id=' +
    encodeURIComponent(uid) + '&tenant_id=' + TENANT + '&start_at=' + ymd(from) + '&end_at=' + ymd(to),
    { credentials: 'include' })).json();
  if (!sch || sch.success === false || !sch.result || !Array.isArray(sch.result.list)) {
    return { ok: false, error: '课表请求失败，请确认登录状态后重试' };
  }
  var days = sch.result.list;

  var matched = [];
  days.forEach(function (day) {
    if (day.day !== date) return;
    (day.course || []).forEach(function (c) {
      if (!keyword || String(c.course_title || '').indexOf(keyword) >= 0) matched.push(c);
    });
  });

  if (!matched.length) {
    var avail = [];
    days.forEach(function (day) { (day.course || []).forEach(function (c) { avail.push(day.day + ' ' + c.course_title); }); });
    return { ok: false, error: '该日期没有匹配「' + keyword + '」的课', hint: '本周有课的条目：', available: avail };
  }
  if (matched.length > 1 && opts.pick === undefined) {
    return { ok: false, error: '匹配到多节课，请用更长的关键词，或加 {pick: 序号}', matches: matched.map(function (c, i) { return { pick: i, title: c.course_title, time: c.begin_time, room: c.room_name }; }) };
  }
  var idx = opts.pick === undefined ? 0 : opts.pick;
  if (!Number.isInteger(idx) || idx < 0 || idx >= matched.length) {
    return { ok: false, error: 'pick 超出范围：' + date + ' 只匹配到 ' + matched.length + ' 节，可选 0~' + (matched.length - 1) };
  }
  var c = matched[idx];

  function hhmm(ts) {
    var x = new Date(Number(ts) * 1000);
    return String(x.getHours()).padStart(2, '0') + ':' + String(x.getMinutes()).padStart(2, '0');
  }
  function mmss(sec) {
    sec = Math.floor(sec);
    return String(Math.floor(sec / 60)).padStart(2, '0') + ':' + String(sec % 60).padStart(2, '0');
  }

  var sid = String(c.id), cid = String(c.course_id);
  var meta = {
    date: date,
    course_title: c.course_title,
    teacher_name: c.teacher_name,
    teachers: (c.teachers || []).map(function (t) { return t.realname; }),
    room_name: c.room_name,
    start: hhmm(c.start_at), end: hhmm(c.end_at),
    status_label: c.status_label,
    sub_id: sid, course_id: cid
  };

  // 3) 课件帧。注意：**不要传 page / per-page**，一传就变成每页 10 条
  var ppt = await (await fetch(API + '/courseapi/v2/schedule/search-ppt?course_id=' +
    encodeURIComponent(cid) + '&sub_id=' + encodeURIComponent(sid), { credentials: 'include' })).json();
  if (!ppt || !Array.isArray(ppt.list) || (ppt.code != null && Number(ppt.code) !== 0)) {
    return { ok: false, error: '课件请求失败，请确认登录状态后重试' };
  }
  var allFrames = ppt.list.map(function (r) {
    var p = {};
    try { p = JSON.parse(r.content) || {}; } catch (e) {}
    return {
      sec: r.created_sec,               // 相对录音起点的秒数
      clock: mmss(r.created_sec),
      img: p.pptimgurl || '',           // 免登录可直接下载
      thumb: p.pptthumb || '',
      is_key: !!p.is_key                // 实测恒 false，别依赖
    };
  }).filter(function (f) { return f.sec >= minSec && f.sec <= maxSec; });
  // withFrames:false 时只报数量、不返回列表——实测一节课可达 346 帧，
  // 先拿转写写正文、再按段挑几帧核对，是省上下文的关键
  var frames = opts.withFrames === false ? [] : allFrames;

  // 4) 平台语音转写
  var tr = await (await fetch(API + '/courseapi/v3/web-socket/search-trans-result?sub_id=' +
    encodeURIComponent(sid), { credentials: 'include' })).json();
  if (!tr || !Array.isArray(tr.list) || (tr.code != null && Number(tr.code) !== 0)) {
    return { ok: false, error: '转写请求失败，请确认登录状态后重试' };
  }
  var item = tr.list[0] || null;
  function segments(value) {
    if (typeof value === 'string') {
      try { value = JSON.parse(value); } catch (e) { return []; }
    }
    return Array.isArray(value) ? value : [];
  }
  var segs = item ? segments(item.all_content) : [];
  if (item && !segs.length) segs = segments(item.trans_content);
  var available = segs.some(function (segment) {
    return segment && String(segment.Text || '').trim();
  });
  var merged = [];
  segs.forEach(function (s) {
    if (!s || !Number.isFinite(Number(s.BeginSec)) || !Number.isFinite(Number(s.EndSec))) return;
    if (Number(s.EndSec) > maxSec) return;
    if (Number(s.EndSec) <= minSec) return;   // 完全落在本段之前
    var t = String(s.Text || '').trim();
    if (!t) return;
    var last = merged[merged.length - 1];
    // 平台分段本身是连续的，只按间隔合并会塌成几大块，必须同时限制跨度与长度
    if (last && Number(s.BeginSec) - last.e <= 2 && (Number(s.EndSec) - last.b) < 40 && (last.txt.length + t.length) < 220) {
      last.txt += t; last.e = Number(s.EndSec);
    } else {
      merged.push({ b: Number(s.BeginSec), e: Number(s.EndSec), txt: t });
    }
  });

  return {
    ok: true,
    meta: meta,
    transcript: {
      available: available,
      source: available ? ('平台语音识别 trans_type=' + item.trans_type) : '无（sub_status 未生成或该课无回放）',
      total_segments: segs.length,
      total_chars: item ? item.zh_num : 0,
      exported: merged.length,
      exported_chars: merged.reduce(function (a, m) { return a + m.txt.length; }, 0),
      text: merged.map(function (m) { return '**[' + mmss(m.b) + ']** ' + m.txt; }).join('\n\n')
    },
    frames: {
      total_all: (ppt.list || []).length,   // 该课全部帧数，不受时间窗影响
      total: allFrames.length,              // **本次窗口内**的帧数（传了 minSec/maxSec 时会小于 total_all）
      list: frames,
      note: 'img 链接无鉴权，任何人拿到都能看 —— 等同课程内容，不要贴到公开位置。'
    }
  };
}


/*
 * zccRecent() —— 列出最近 N 天里有课的日期
 *
 * 为什么需要它：zccFetch 要求你报具体日期，但同学常常忘记"上周三是几号"。
 * 这个函数把最近 N 天的课表扫一遍，只返回有课的日子，省得用户自己翻日历。
 *
 * 用法：
 *   await zccRecent()                       // 默认最近 14 天
 *   await zccRecent({days: 30})             // 放大到 30 天
 *   await zccRecent({keyword: '自媒体'})     // 只看含关键词的课
 *
 * 返回：{ days: [ { date, weekday, courses: [ { course_title, begin, end, room_name, sub_id, course_id, status_label } ] } ] }
 *       days 按日期升序；没有匹配时 days 为 []，并给一句 hint。
 */
async function zccRecent(opts) {
  var API = 'https://yjapi.hzcu.edu.cn';
  var TENANT = '21';
  var WD = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'];
  opts = opts || {};
  var days = Number.isSafeInteger(opts.days) && opts.days > 0 ? opts.days : 14;

  function ymd(x) {
    return x.getFullYear() + '-' + String(x.getMonth() + 1).padStart(2, '0') + '-' + String(x.getDate()).padStart(2, '0');
  }
  function hhmm(ts) {
    var x = new Date(Number(ts) * 1000);
    return String(x.getHours()).padStart(2, '0') + ':' + String(x.getMinutes()).padStart(2, '0');
  }

  var uid = '';
  try {
    var u = JSON.parse(sessionStorage.getItem('user') || '{}');
    uid = String(u.user_id || u.id || '');
  } catch (e) {}
  if (!uid) {
    var m = document.cookie.match(/(?:^|; )login_cmc_id=([^;]+)/);
    if (m) uid = decodeURIComponent(m[1]);
  }
  if (!uid) throw new Error('未识别到登录身份，请先在浏览器登录 https://classroom.hzcu.edu.cn/');

  var today = new Date();
  today.setHours(0, 0, 0, 0);
  var end = today;                 // 从今天往前推
  var remaining = days;
  var seen = {}, found = [];

  // 接口按周设计（名字就叫 get-week-schedules）；这里按 7 天一段往前扫。
  // 注：是否真的拒绝更长区间**未实测**——分段即使多余也无害。
  while (remaining > 0) {
    var span = Math.min(7, remaining);
    var start = new Date(end.getTime() - (span - 1) * 864e5);
    var j;
    try {
      j = await (await fetch(API + '/courseapi/v2/schedule/get-week-schedules?user_id=' +
        encodeURIComponent(uid) + '&tenant_id=' + TENANT +
        '&start_at=' + ymd(start) + '&end_at=' + ymd(end), { credentials: 'include' })).json();
    } catch (e) {
      return { error: '取课表失败', days: [] };
    }
    if (!j || j.success === false || !j.result || !Array.isArray(j.result.list)) {
      return { error: '课表请求失败，请确认登录状态后重试', days: [] };
    }
    var list = j.result.list;
    list.forEach(function (day) {
      if (seen[day.day]) return;
      seen[day.day] = 1;
      var cs = (day.course || []).filter(function (c) {
        return !opts.keyword || String(c.course_title || '').indexOf(opts.keyword) >= 0;
      });
      if (!cs.length) return;
      found.push({
        date: day.day,
        weekday: WD[new Date(day.day + 'T00:00:00').getDay()],
        courses: cs.map(function (c) {
          return {
            course_title: c.course_title,
            begin: hhmm(c.start_at), end: hhmm(c.end_at),
            room_name: c.room_name,
            sub_id: String(c.id), course_id: String(c.course_id),
            status_label: c.status_label
          };
        })
      });
    });
    end = new Date(start.getTime() - 864e5);
    remaining -= span;
  }

  found.sort(function (a, b) { return a.date < b.date ? -1 : (a.date > b.date ? 1 : 0); });
  return {
    days: found,
    count: found.length,
    hint: found.length
      ? '挑一个日期，配课程关键词交给 zccFetch(日期, 关键词)'
      : '最近 ' + days + ' 天没有匹配的课；可加大 {days: 30} 或去掉 keyword 再试'
  };
}

/* ==========================================================================
   handwrite.js — 手写仿写工作台
   ① 纸张（照片识别 → 毫米网格） ② 写字（逐字采集笔画） ③ 排版 ④ 导出
   依赖 app.js 里的全局函数：$ / $$ / api / toast
   ========================================================================== */

'use strict';

const HW_LOGICAL = 520; // 写字画布的逻辑边长（px）
const HW_PAD = 52; // 字格内边距：字格区域 = 520 - 2*52
const HW_ASCENT = 750; // UPM 里的上升高度（与后端一致）
const HW_DESCENT = -250;

const HW = {
  ready: false,
  step: 'paper',
  papers: [],
  kits: [],
  paper: null, // 当前纸张对象
  paperImage: null, // 照片预览 data URL（仅界面用）
  photoToken: null, // 新分析出的照片 token，保存纸张时带上
  kitId: '',
  kernel: {}, // 当前手写库 detail（char -> variants）
  content: '',
  options: {
    font_scale: 0.96,
    tracking_mm: 0.0,
    x_offset_mm: 0,
    y_offset_mm: 0,
    jitter_mm: 0.14,
    rotation_deg: 1.1,
    align: 'left',
    seed: 7,
  },
  // 采集状态
  queue: [], // [{char, done, skipped}]
  cur: 0,
  variantTarget: 1,
  stroke: 55,
  variants: [], // 已写好的变体（UPM 坐标）
  strokes: [], // 当前这一遍的笔画
  drawing: null,
  busy: false,
  lastPdf: '',
};

/* ------------------------------------------------------------------ utils */

function hwNum(id, fallback = 0) {
  const el = $(id);
  const value = parseFloat(el ? el.value : '');
  return Number.isFinite(value) ? value : fallback;
}

function hwInt(id, fallback = 0) {
  const value = parseInt($(id) ? $(id).value : '', 10);
  return Number.isFinite(value) ? value : fallback;
}

function hwSetStatus(text, kind) {
  const el = $('#hw-write-status');
  if (el) {
    el.textContent = text || '';
    el.dataset.kind = kind || '';
  }
}

function hwPaperStatus(text) {
  const el = $('#hw-paper-status');
  if (el) el.textContent = text || '';
}

function hwStep(name) {
  HW.step = name;
  $$('.hw-step').forEach((btn) => btn.classList.toggle('active', btn.dataset.step === name));
  $$('.hw-panel').forEach((panel) => panel.classList.toggle('active', panel.dataset.panel === name));
  if (name === 'layout' && !HW.content.trim()) {
    const ta = $('#hw-content');
    if (ta && ta.value.trim()) HW.content = ta.value;
  }
  if (name === 'write') renderQueue();
  scheduleSessionSave();
}

/* ------------------------------------------------------------------ 纸张 */

function paperFromInputs() {
  const pageW = hwNum('#hw-page-w', 210);
  const pageH = hwNum('#hw-page-h', 297);
  const firstY = hwNum('#hw-first-y', 24);
  const pitch = Math.max(2, hwNum('#hw-pitch', 10));
  const count = Math.max(1, hwInt('#hw-row-count', 24));
  const rows = [];
  let y = firstY;
  for (let i = 0; i < count && y < pageH - 2; i += 1) {
    rows.push(Math.round(y * 100) / 100);
    y += pitch;
  }
  const colPitch = hwNum('#hw-col-pitch', 0);
  const colCount = hwInt('#hw-col-count', 0);
  let cols = null;
  if (colPitch > 0.5 && colCount > 0) {
    cols = {
      x0_mm: hwNum('#hw-margin-l', 16),
      pitch_mm: colPitch,
      count: colCount,
    };
  }
  const existing = HW.paper || {};
  return {
    id: existing.id || undefined,
    created: existing.created || undefined,
    name: ($('#hw-paper-name') && $('#hw-paper-name').value.trim()) || '我的作业纸',
    page_w_mm: pageW,
    page_h_mm: pageH,
    rows: { y_mm: rows, pitch_mm: pitch },
    cols,
    margin_l_mm: hwNum('#hw-margin-l', 16),
    margin_r_mm: hwNum('#hw-margin-r', 16),
    photo: existing.photo || null,
    photo_box: existing.photo_box || null,
    guide: cols ? 'grid' : 'ruled',
  };
}

function fillPaperInputs(paper) {
  if (!paper) return;
  $('#hw-page-w').value = paper.page_w_mm || 210;
  $('#hw-page-h').value = paper.page_h_mm || 297;
  $('#hw-paper-name').value = paper.name || '';
  $('#hw-margin-l').value = paper.margin_l_mm ?? 16;
  $('#hw-margin-r').value = paper.margin_r_mm ?? 16;
  const rows = (paper.rows && paper.rows.y_mm) || [];
  if (rows.length) {
    const pitch =
      rows.length > 1 ? Math.round(((rows[rows.length - 1] - rows[0]) / (rows.length - 1)) * 10) / 10 : 10;
    $('#hw-first-y').value = rows[0];
    $('#hw-pitch').value = pitch || (paper.rows && paper.rows.pitch_mm) || 10;
    $('#hw-row-count').value = rows.length;
  } else {
    $('#hw-first-y').value = 24;
    $('#hw-pitch').value = 10;
    $('#hw-row-count').value = 24;
  }
  const cols = paper.cols || null;
  $('#hw-col-pitch').value = cols ? cols.pitch_mm : 0;
  $('#hw-col-count').value = cols ? cols.count : 0;
  syncPageSizeSelect(paper.page_w_mm, paper.page_h_mm);
}

function syncPageSizeSelect(w, h) {
  const sel = $('#hw-page-size');
  if (!sel) return;
  const key = `${w}x${h}`;
  let found = false;
  for (const opt of sel.options) {
    if (opt.value === key) {
      sel.value = key;
      found = true;
      break;
    }
  }
  if (!found) sel.value = 'custom';
}

function drawPaperCanvas() {
  const canvas = $('#hw-paper-canvas');
  if (!canvas) return;
  const paper = paperFromInputs();
  HW.paper = Object.assign({}, HW.paper || {}, paper, { id: HW.paper && HW.paper.id, photo: (HW.paper && HW.paper.photo) || null });
  const dpr = window.devicePixelRatio || 1;
  const stage = canvas.parentElement;
  const cssW = Math.max(180, Math.min(430, (stage.clientWidth || 320) - 4));
  const cssH = cssW * (paper.page_h_mm / paper.page_w_mm);
  canvas.style.width = `${cssW}px`;
  canvas.style.height = `${cssH}px`;
  canvas.width = Math.round(cssW * dpr);
  canvas.height = Math.round(cssH * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, cssW, cssH);

  const sx = cssW / paper.page_w_mm;
  const sy = cssH / paper.page_h_mm;

  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, cssW, cssH);

  if (HW.paperImage) {
    const img = new Image();
    img.onload = () => {
      ctx.drawImage(img, 0, 0, cssW, cssH);
      drawPaperGrid(ctx, paper, sx, sy, cssW, cssH);
    };
    img.src = HW.paperImage;
  } else {
    drawPaperGrid(ctx, paper, sx, sy, cssW, cssH);
  }

  ctx.strokeStyle = 'rgba(120, 128, 148, 0.45)';
  ctx.lineWidth = 1;
  ctx.strokeRect(0.5, 0.5, cssW - 1, cssH - 1);
}

function drawPaperGrid(ctx, paper, sx, sy, cssW, cssH) {
  ctx.save();
  ctx.strokeStyle = 'rgba(86, 132, 214, 0.55)';
  ctx.lineWidth = 1;
  for (const y of (paper.rows && paper.rows.y_mm) || []) {
    const py = y * sy;
    if (py < 0 || py > cssH) continue;
    ctx.beginPath();
    ctx.moveTo(0, py);
    ctx.lineTo(cssW, py);
    ctx.stroke();
  }
  if (paper.cols) {
    ctx.strokeStyle = 'rgba(86, 132, 214, 0.32)';
    for (let i = 0; i <= paper.cols.count; i += 1) {
      const px = (paper.cols.x0_mm + i * paper.cols.pitch_mm) * sx;
      if (px < 0 || px > cssW) continue;
      ctx.beginPath();
      ctx.moveTo(px, 0);
      ctx.lineTo(px, cssH);
      ctx.stroke();
    }
  }
  ctx.restore();
}

function refreshPaperList() {
  const sel = $('#hw-paper-select');
  if (!sel) return;
  const currentId = HW.paper && HW.paper.id;
  sel.innerHTML = '';
  const blank = document.createElement('option');
  blank.value = '';
  blank.textContent = '（新纸张）';
  sel.appendChild(blank);
  for (const item of HW.papers) {
    const opt = document.createElement('option');
    opt.value = item.id;
    opt.textContent = `${item.name} · ${item.row_count} 行`;
    sel.appendChild(opt);
  }
  if (currentId) sel.value = currentId;
}

async function loadPaperById(paperId) {
  const item = HW.papers.find((p) => p.id === paperId);
  if (!item) return;
  // papers 列表只有摘要，完整数据要再问一次后端
  const res = await api('hw_get_paper', paperId);
  if (!res || !res.ok) {
    toast((res && res.message) || '读取纸张失败');
    return;
  }
  HW.paper = res.paper;
  HW.paperImage = res.image || null;
  fillPaperInputs(HW.paper);
  drawPaperCanvas();
  hwPaperStatus(`已载入「${HW.paper.name}」。`);
  scheduleSessionSave();
}

async function analyzePhoto(file) {
  if (!file) return;
  hwPaperStatus('正在分析照片……');
  const dataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(file);
  });
  const w = hwNum('#hw-page-w', 210);
  const h = hwNum('#hw-page-h', 297);
  const res = await api('hw_analyze_paper', dataUrl, w, h);
  if (!res || !res.ok) {
    hwPaperStatus(`识别失败：${(res && (res.message || res.error)) || '未知错误'}`);
    return;
  }
  HW.paperImage = res.preview || null;
  HW.photoToken = res.photo_token || null;
  const rows = (res.rows && res.rows.y_mm) || [];
  if (rows.length) {
    $('#hw-first-y').value = rows[0];
    $('#hw-pitch').value = res.rows.pitch_mm || Math.round(((rows[rows.length - 1] - rows[0]) / Math.max(1, rows.length - 1)) * 10) / 10;
    $('#hw-row-count').value = rows.length;
  }
  const cols = res.cols || null;
  if (cols) {
    $('#hw-col-pitch').value = cols.pitch_mm;
    $('#hw-col-count').value = cols.count;
    $('#hw-margin-l').value = Math.round(cols.x0_mm * 10) / 10;
  } else {
    $('#hw-col-pitch').value = 0;
    $('#hw-col-count').value = 0;
  }
  if (HW.paper) {
    HW.paper.photo_box = res.box || null;
    HW.paper.photo = null; // 新照片还没有落盘
  }
  drawPaperCanvas();
  const notes = (res.notes || []).join(' ');
  hwPaperStatus(
    `识别到 ${rows.length} 条行线${rows.length ? `，行距约 ${res.rows.pitch_mm || '?'} mm` : ''}${
      cols ? `，${cols.count} 列格子` : ''
    }。${notes}`
  );
  scheduleSessionSave();
}

async function savePaper() {
  const paper = paperFromInputs();
  if (HW.photoToken) paper.photo_token = HW.photoToken;
  const res = await api('hw_save_paper', paper);
  if (!res || !res.ok) {
    toast((res && res.message) || '保存纸张失败');
    return;
  }
  HW.paper = res.paper;
  HW.photoToken = null;
  HW.paperImage = HW.paperImage; // 保留预览
  await refreshState();
  refreshPaperList();
  hwPaperStatus(`已保存「${HW.paper.name}」。`);
  scheduleSessionSave();
}

async function deletePaper() {
  if (!HW.paper || !HW.paper.id) {
    hwPaperStatus('这张纸还没有保存，不用删除。');
    return;
  }
  if (!window.confirm(`删除纸张「${HW.paper.name}」？`)) return;
  await api('hw_delete_paper', HW.paper.id);
  HW.paper = null;
  HW.paperImage = null;
  HW.photoToken = null;
  await refreshState();
  refreshPaperList();
  drawPaperCanvas();
  hwPaperStatus('已删除。');
  scheduleSessionSave();
}

/* ------------------------------------------------------------------ 写字 */

function upmToPx(x, y) {
  const inner = HW_LOGICAL - HW_PAD * 2;
  return [HW_PAD + (x / 1000) * inner, HW_PAD + ((HW_ASCENT - y) / 1000) * inner];
}

function pxToUpm(x, y) {
  const inner = HW_LOGICAL - HW_PAD * 2;
  return [(x - HW_PAD) / inner * 1000, HW_ASCENT - (y - HW_PAD) / inner * 1000];
}

function canvasPoint(event) {
  const canvas = $('#hw-glyph-canvas');
  const rect = canvas.getBoundingClientRect();
  return [
    ((event.clientX - rect.left) / rect.width) * HW_LOGICAL,
    ((event.clientY - rect.top) / rect.height) * HW_LOGICAL,
  ];
}

function glyphStrokeWidth() {
  const inner = HW_LOGICAL - HW_PAD * 2;
  return Math.max(1, (HW.stroke / 1000) * inner);
}

function drawStrokes(ctx, strokes, color) {
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.lineWidth = glyphStrokeWidth();
  ctx.lineCap = 'round';
  ctx.lineJoin = 'round';
  for (const stroke of strokes) {
    if (!stroke || !stroke.length) continue;
    const pts = stroke.map((p) => upmToPx(p[0], p[1]));
    if (pts.length === 1) {
      ctx.beginPath();
      ctx.arc(pts[0][0], pts[0][1], glyphStrokeWidth() / 2, 0, Math.PI * 2);
      ctx.fill();
      continue;
    }
    ctx.beginPath();
    ctx.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < pts.length; i += 1) ctx.lineTo(pts[i][0], pts[i][1]);
    ctx.stroke();
  }
}

function renderGlyphCanvas() {
  const canvas = $('#hw-glyph-canvas');
  if (!canvas) return;
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(HW_LOGICAL * dpr);
  canvas.height = Math.round(HW_LOGICAL * dpr);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, HW_LOGICAL, HW_LOGICAL);

  // paper
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(0, 0, HW_LOGICAL, HW_LOGICAL);

  const inner = HW_LOGICAL - HW_PAD * 2;
  const baseY = HW_PAD + (HW_ASCENT / 1000) * inner;

  // guide lines: top, baseline, bottom
  ctx.save();
  ctx.setLineDash([5, 6]);
  ctx.strokeStyle = 'rgba(120, 130, 150, 0.5)';
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(HW_PAD, HW_PAD);
  ctx.lineTo(HW_PAD + inner, HW_PAD);
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(HW_PAD, HW_PAD + inner);
  ctx.lineTo(HW_PAD + inner, HW_PAD + inner);
  ctx.stroke();
  ctx.restore();

  ctx.strokeStyle = 'rgba(72, 128, 220, 0.55)';
  ctx.lineWidth = 1.4;
  ctx.beginPath();
  ctx.moveTo(HW_PAD, baseY);
  ctx.lineTo(HW_PAD + inner, baseY);
  ctx.stroke();

  // ghost glyph
  const item = HW.queue[HW.cur];
  if (item && item.char) {
    ctx.save();
    ctx.fillStyle = 'rgba(20, 26, 40, 0.10)';
    ctx.font = `${Math.round(inner * 0.78)}px "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'alphabetic';
    ctx.fillText(item.char, HW_PAD + inner / 2, baseY);
    ctx.restore();
  }

  drawStrokes(ctx, HW.strokes, '#1b1e27');
  if (HW.drawing && HW.drawing.length > 1) {
    drawStrokes(ctx, [HW.drawing], '#1b1e27');
  }
}

function currentItem() {
  return HW.queue[HW.cur] || null;
}

function renderQueue() {
  const el = $('#hw-queue');
  if (!el) return;
  if (!HW.queue.length) {
    el.innerHTML = '<p class="empty">提取后这里会列出每个要写的字。</p>';
    return;
  }
  el.innerHTML = '';
  const wrap = document.createElement('div');
  wrap.className = 'hw-q-grid';
  HW.queue.forEach((item, index) => {
    const cell = document.createElement('button');
    cell.type = 'button';
    cell.className = 'hw-q';
    if (item.done) cell.classList.add('done');
    if (item.skipped) cell.classList.add('skipped');
    if (index === HW.cur) cell.classList.add('current');
    cell.textContent = item.char;
    cell.title = item.done
      ? '已写完（点击重写）'
      : item.skipped
        ? '已跳过（排版时按你的笔迹自动生成）'
        : '点击切换到这一个字';
    cell.addEventListener('click', () => switchChar(index));
    wrap.appendChild(cell);
  });
  el.appendChild(wrap);
}

function switchChar(index) {
  if (index === HW.cur) return;
  if (HW.strokes.length) {
    // keep what was already written instead of throwing it away
    commitChar(true);
  }
  HW.cur = index;
  HW.variants = [];
  HW.strokes = [];
  HW.drawing = null;
  renderGlyphCanvas();
  renderQueue();
  updateWriteStatus();
}

function updateWriteStatus() {
  if (!HW.queue.length) {
    hwSetStatus('先在上面提取要写的字。');
    return;
  }
  const pending = HW.queue.filter((q) => !q.done && !q.skipped);
  if (!pending.length) {
    const done = HW.queue.filter((q) => q.done).length;
    const skipped = HW.queue.filter((q) => q.skipped).length;
    hwSetStatus(`队列都处理完了：写了 ${done} 个，跳过 ${skipped} 个。去下一步排版吧。`, 'ok');
    return;
  }
  const item = currentItem();
  if (!item || item.done || item.skipped) {
    hwSetStatus(`还剩 ${pending.length} 个字没写，点右边的字继续。`);
    return;
  }
  hwSetStatus(`正在写「${item.char}」 · 还剩 ${pending.length} 个字 · 写一遍就够`);
}

async function ensureKit() {
  if (HW.kitId) return HW.kitId;
  if (!HW.kits.length) {
    const res = await api('hw_create_kit', '我的手写', HW.stroke);
    if (!res || !res.ok) {
      toast((res && res.message) || '创建手写库失败');
      return '';
    }
    await refreshState();
    HW.kitId = res.kit.id;
    refreshKitSelect();
  }
  if (!HW.kitId && HW.kits.length) HW.kitId = HW.kits[0].id;
  if (!HW.kitId) return '';
  await loadKitDetail();
  return HW.kitId;
}

async function loadKitDetail() {
  if (!HW.kitId) {
    HW.kernel = {};
    return;
  }
  const res = await api('hw_kit_detail', HW.kitId);
  if (res && res.ok) {
    HW.kernel = {};
    for (const entry of res.entries || []) HW.kernel[entry.char] = entry.variants;
  }
}

function refreshKitSelect() {
  const sel = $('#hw-kit-select');
  if (!sel) return;
  sel.innerHTML = '';
  if (!HW.kits.length) {
    const opt = document.createElement('option');
    opt.value = '';
    opt.textContent = '（还没有手写库）';
    sel.appendChild(opt);
    return;
  }
  for (const kit of HW.kits) {
    const opt = document.createElement('option');
    opt.value = kit.id;
    opt.textContent = `${kit.name} · ${kit.glyph_count} 字`;
    sel.appendChild(opt);
  }
  sel.value = HW.kitId;
}

async function extractChars() {
  const text = ($('#hw-chars-input') && $('#hw-chars-input').value) || '';
  if (!text.trim()) {
    $('#hw-chars-status').textContent = '先把内容贴进来。';
    return;
  }
  const kit = await ensureKit();
  if (!kit) return;
  const res = await api('hw_extract_chars', text, kit);
  if (!res || !res.ok) {
    toast((res && res.message) || '提取失败');
    return;
  }
  if (!res.needed.length) {
    $('#hw-chars-status').textContent = '这段内容里没有需要手写的字。';
    return;
  }
  const existing = new Set(Object.keys(HW.kernel));
  HW.queue = res.needed.map((char) => ({ char, done: existing.has(char), skipped: false }));
  HW.cur = Math.max(0, HW.queue.findIndex((q) => !q.done));
  if (HW.cur < 0) HW.cur = 0;
  HW.variants = [];
  HW.strokes = [];
  const missing = HW.queue.filter((q) => !q.done).length;
  $('#hw-chars-status').textContent =
    `这段内容需要 ${res.needed.length} 个字，缺 ${missing} 个${missing ? '' : '（都写过了）'}。`;
  renderQueue();
  renderGlyphCanvas();
  updateWriteStatus();
  if (missing === 0) hwSetStatus('这个手写库已经覆盖了全部字符，可以直接去排版。');
}

async function addCommonChars() {
  const kit = await ensureKit();
  if (!kit) return;
  const res = await api('hw_suggest_chars', true);
  if (!res || !res.ok) return;
  const existing = new Set(Object.keys(HW.kernel));
  const inQueue = new Set(HW.queue.map((q) => q.char));
  let added = 0;
  for (const char of res.chars) {
    if (existing.has(char) || inQueue.has(char)) continue;
    HW.queue.push({ char, done: false, skipped: false });
    added += 1;
  }
  renderQueue();
  renderGlyphCanvas();
  updateWriteStatus();
  $('#hw-chars-status').textContent = `加入了 ${added} 个常用字符，队列共 ${HW.queue.length} 个。`;
}

async function commitChar(silent) {
  const item = currentItem();
  if (!item) return;
  if (!HW.strokes.length) {
    if (!silent) toast('这个字还没有动笔。');
    return;
  }
  const variants = HW.variants.concat([HW.strokes]);
  const kit = await ensureKit();
  if (!kit) return;
  const res = await api('hw_save_glyph', kit, item.char, variants.map((s) => ({ strokes: s })));
  if (!res || !res.ok) {
    toast((res && res.message) || '保存这个字失败');
    return;
  }
  item.done = true;
  item.variants = variants.length;
  HW.kernel[item.char] = variants.length;
  HW.variants = [];
  HW.strokes = [];
  HW.drawing = null;
  // move to the next unfinished character
  const next = HW.queue.findIndex((q) => !q.done && !q.skipped);
  if (next >= 0) {
    HW.cur = next;
  }
  renderQueue();
  renderGlyphCanvas();
  updateWriteStatus();
  scheduleSessionSave();
}

function finishVariant() {
  if (!HW.strokes.length) {
    toast('先写一遍这个字。');
    return;
  }
  // commitChar collects HW.variants + HW.strokes itself; one pass is enough
  commitChar(false);
}

function undoStroke() {
  if (HW.strokes.length) {
    HW.strokes.pop();
    renderGlyphCanvas();
  } else if (HW.variants.length) {
    HW.variants.pop();
    updateWriteStatus();
    toast('撤销了上一个字，接着写就好。', 'info');
  }
}

function clearChar() {
  HW.strokes = [];
  HW.variants = [];
  HW.drawing = null;
  renderGlyphCanvas();
  updateWriteStatus();
}

function skipChar() {
  const item = currentItem();
  if (!item) return;
  item.skipped = true;
  HW.strokes = [];
  HW.variants = [];
  const next = HW.queue.findIndex((q) => !q.done && !q.skipped);
  if (next >= 0) {
    HW.cur = next;
    renderGlyphCanvas();
  }
  renderQueue();
  updateWriteStatus();
}

/* --------------------------------------------------------- 手写库管理 */

async function newKit() {
  const name = window.prompt('给这个手写库起个名字', '我的手写');
  if (name === null) return;
  const res = await api('hw_create_kit', name || '我的手写', HW.stroke);
  if (!res || !res.ok) {
    toast((res && res.message) || '创建失败');
    return;
  }
  await refreshState();
  HW.kitId = res.kit.id;
  HW.kernel = {};
  refreshKitSelect();
  $('#hw-chars-status').textContent = '新库是空的，先提取要写的字。';
  renderQueue();
  updateWriteStatus();
  scheduleSessionSave();
}

async function deleteKit() {
  if (!HW.kitId) return;
  const kit = HW.kits.find((k) => k.id === HW.kitId);
  if (!window.confirm(`删除手写库「${(kit && kit.name) || HW.kitId}」？写过的字都会没有。`)) return;
  await api('hw_delete_kit', HW.kitId);
  HW.kitId = '';
  HW.kernel = {};
  HW.queue = [];
  await refreshState();
  refreshKitSelect();
  renderQueue();
  renderGlyphCanvas();
  updateWriteStatus();
  scheduleSessionSave();
}

async function exportKitBackup() {
  if (!HW.kitId) return toast('还没有手写库。');
  const res = await api('hw_export_kit', HW.kitId);
  if (!res || !res.ok) {
    toast((res && res.message) || '导出失败');
    return;
  }
  hwPaperStatus('备份已导出。');
  toast(`备份已导出：${res.path}`, 'info');
}

async function importKitBackup(file) {
  if (!file) return;
  const text = await file.text();
  const res = await api('hw_import_kit', text);
  if (!res || !res.ok) {
    toast((res && res.message) || '导入失败');
    return;
  }
  await refreshState();
  HW.kitId = res.kit.id;
  refreshKitSelect();
  await loadKitDetail();
  updateWriteStatus();
  toast(`已导入「${res.kit.name}」，${res.glyph_count} 个字。`, 'info');
  scheduleSessionSave();
}

async function exportFont() {
  if (!HW.kitId) return toast('还没有手写库。');
  const res = await api('hw_export_font', HW.kitId);
  if (!res || !res.ok) {
    toast((res && res.message) || '生成字体失败');
    return;
  }
  toast(`字体已生成（${res.variants} 个变体）：${res.paths.join('  ')}`, 'info');
  $('#hw-chars-status').textContent = `字体文件：${res.paths[0]}（双击就能装进系统字体）`;
}

/* ------------------------------------------------------------------ 排版 */

function readOptionsFromInputs() {
  HW.options.font_scale = hwNum('#hw-font-scale', 84) / 100;
  HW.options.tracking_mm = hwNum('#hw-tracking', 0) / 10;
  HW.options.x_offset_mm = hwNum('#hw-x-offset', 0);
  HW.options.y_offset_mm = hwNum('#hw-y-offset', 0);
  HW.options.jitter_mm = hwNum('#hw-jitter', 14) / 100;
  HW.options.rotation_deg = hwNum('#hw-rotation', 11) / 10;
  HW.options.align = ($('#hw-align') && $('#hw-align').value) || 'left';
  $('#hw-v-font-scale').textContent = `${Math.round(HW.options.font_scale * 100)}%`;
  $('#hw-v-tracking').textContent = HW.options.tracking_mm.toFixed(1);
  $('#hw-v-x').textContent = String(Math.round(HW.options.x_offset_mm));
  $('#hw-v-y').textContent = String(Math.round(HW.options.y_offset_mm));
  $('#hw-v-jitter').textContent = HW.options.jitter_mm.toFixed(2);
  $('#hw-v-rot').textContent = HW.options.rotation_deg.toFixed(1);
}

function fillOptionsInputs(options) {
  const o = Object.assign({}, HW.options, options || {});
  $('#hw-font-scale').value = Math.round(o.font_scale * 100);
  $('#hw-tracking').value = Math.round(o.tracking_mm * 10);
  $('#hw-x-offset').value = Math.round(o.x_offset_mm);
  $('#hw-y-offset').value = Math.round(o.y_offset_mm);
  $('#hw-jitter').value = Math.round(o.jitter_mm * 100);
  $('#hw-rotation').value = Math.round(o.rotation_deg * 10);
  $('#hw-align').value = o.align || 'left';
  readOptionsFromInputs();
}

let hwLayoutTimer = null;
function scheduleTypeset(delay = 650) {
  clearTimeout(hwLayoutTimer);
  hwLayoutTimer = setTimeout(() => {
    if (HW.content.trim()) typeset(false);
  }, delay);
}

async function typeset(manual) {
  const ta = $('#hw-content');
  if (ta) HW.content = ta.value;
  if (!HW.content.trim()) {
    if (manual) $('#hw-typeset-status').textContent = '先写点内容。';
    return;
  }
  const paper = paperFromInputs();
  HW.paper = Object.assign({}, HW.paper || {}, paper);
  readOptionsFromInputs();
  $('#hw-typeset-status').textContent = '排版中……';
  const res = await api('hw_typeset', HW.content, HW.paper, HW.kitId || '', HW.options, 4, 108);
  if (!res || !res.ok) {
    $('#hw-typeset-status').textContent = `排版失败：${(res && res.message) || '未知错误'}`;
    return;
  }
  renderPreviews(res);
  $('#hw-typeset-status').textContent =
    `${res.page_count} 页 · ${res.stats.chars} 个字 · ${res.stats.formulas} 个公式`;
  const note = [];
  if (res.stats && res.stats.synthesized) note.push(`有 ${res.stats.synthesized} 个字没写过，已按你的笔迹自动生成。`);
  if (res.missing_count) note.push(`有 ${res.missing_count} 个字还没写（${res.missing.slice(0, 8).join(' ')}${res.missing_count > 8 ? '…' : ''}），排版里先用系统字体占位。`);
  if ((res.formula_errors || []).length) note.push(`公式没渲染出来：${res.formula_errors.slice(0, 3).join('；')}`);
  if (res.preview_more) note.push(`只预览了前 ${res.preview.length} 页，还有 ${res.preview_more} 页在 PDF 里。`);
  $('#hw-pages-note').textContent = note.join(' ');
  scheduleSessionSave();
}

function renderPreviews(res) {
  const box = $('#hw-pages');
  if (!box) return;
  if (!res.preview || !res.preview.length) {
    box.innerHTML = '<p class="empty">没有生成任何页面。</p>';
    return;
  }
  box.innerHTML = '';
  for (const page of res.preview) {
    const wrap = document.createElement('div');
    wrap.className = 'hw-page';
    const img = document.createElement('img');
    img.src = page.data;
    img.alt = `第 ${page.index + 1} 页`;
    img.loading = 'lazy';
    const tag = document.createElement('span');
    tag.className = 'hw-page-tag';
    tag.textContent = `第 ${page.index + 1} 页 · ${page.width_mm} × ${page.height_mm} mm`;
    wrap.appendChild(img);
    wrap.appendChild(tag);
    box.appendChild(wrap);
  }
}

/* ------------------------------------------------------------------ 导出 */

async function exportPdf() {
  const ta = $('#hw-content');
  if (ta) HW.content = ta.value;
  if (!HW.content.trim()) {
    $('#hw-export-status').textContent = '内容还是空的。';
    return;
  }
  const paper = paperFromInputs();
  HW.paper = Object.assign({}, HW.paper || {}, paper);
  readOptionsFromInputs();
  $('#hw-export-status').textContent = '正在生成 PDF……';
  const showRules = $('#hw-show-rules').checked;
  const showPhoto = $('#hw-show-photo').checked;
  const res = await api('hw_export_pdf', HW.content, HW.paper, HW.kitId || '', HW.options, showRules, showPhoto);
  if (!res || !res.ok) {
    $('#hw-export-status').textContent = `导出失败：${(res && res.message) || '未知错误'}`;
    return;
  }
  HW.lastPdf = res.path;
  $('#hw-export-status').textContent = `已生成 ${res.pages} 页，${(res.bytes / 1024).toFixed(0)} KB：${res.path}`;
  $('#hw-open-pdf').classList.remove('hidden');
  $('#hw-reveal-pdf').classList.remove('hidden');
}

async function printPdf() {
  if (!HW.lastPdf) {
    await exportPdf();
    if (!HW.lastPdf) return;
  }
  const res = await api('hw_print_pdf', HW.lastPdf);
  if (!res || !res.ok) toast((res && res.message) || '打不开打印预览');
}

/* --------------------------------------------------------------- session */

let hwSessionTimer = null;
function scheduleSessionSave() {
  clearTimeout(hwSessionTimer);
  hwSessionTimer = setTimeout(() => {
    if (!HW.ready) return;
    api('hw_save_session', {
      step: HW.step,
      kit_id: HW.kitId,
      paper: HW.paper,
      content: HW.content,
      options: HW.options,
    });
  }, 900);
}

async function refreshState() {
  const res = await api('hw_state');
  if (!res || !res.ok) return;
  HW.papers = res.papers || [];
  HW.kits = res.kits || [];
  refreshPaperList();
  refreshKitSelect();
}

function restoreSession(session) {
  if (!session || typeof session !== 'object') return;
  if (session.kit_id) HW.kitId = session.kit_id;
  if (session.paper && session.paper.page_w_mm) {
    HW.paper = session.paper;
    fillPaperInputs(HW.paper);
  }
  if (session.content) {
    HW.content = session.content;
    $('#hw-content').value = session.content;
    $('#hw-chars-input').value = session.content;
  }
  if (session.options) fillOptionsInputs(session.options);
  if (session.step) hwStep(session.step);
}

/* ------------------------------------------------------------------ init */

async function hwInit() {
  if (HW.ready) return;
  HW.ready = true;
  const res = await api('hw_state');
  if (!res || !res.ok) {
    hwPaperStatus('手写模块初始化失败。');
    return;
  }
  HW.papers = res.papers || [];
  HW.kits = res.kits || [];
  refreshPaperList();
  refreshKitSelect();
  syncPageSizeSelect(hwNum('#hw-page-w', 210), hwNum('#hw-page-h', 297));
  restoreSession(res.session || {});
  if (HW.kitId) await loadKitDetail();
  // 纸张照片如果要显示，得问后端要
  if (HW.paper && HW.paper.photo && HW.paper.id) {
    const img = await api('hw_get_paper', HW.paper.id);
    if (img && img.ok && img.image) HW.paperImage = img.image;
  }
  if (!HW.paper) drawPaperCanvas();
  else {
    drawPaperCanvas();
    hwPaperStatus(`已载入「${HW.paper.name}」。`);
  }
  if (HW.kitId) {
    const kit = HW.kits.find((k) => k.id === HW.kitId);
    if (kit) $('#hw-chars-status').textContent = `手写库「${kit.name}」里已经有 ${kit.glyph_count} 个字。`;
  }
  renderQueue();
  renderGlyphCanvas();
  updateWriteStatus();
  readOptionsFromInputs();
  if (HW.content.trim()) {
    $('#hw-chars-input').value = HW.content;
    scheduleTypeset(1200);
  }
  bindHandwritingEvents();
}

function bindHandwritingEvents() {
  // steps
  $$('.hw-step').forEach((btn) => btn.addEventListener('click', () => hwStep(btn.dataset.step)));

  // paper
  $('#hw-page-size').addEventListener('change', () => {
    const value = $('#hw-page-size').value;
    if (value === 'custom') return;
    const [w, h] = value.split('x').map(Number);
    $('#hw-page-w').value = w;
    $('#hw-page-h').value = h;
    drawPaperCanvas();
  });
  ['#hw-page-w', '#hw-page-h', '#hw-first-y', '#hw-pitch', '#hw-row-count', '#hw-col-pitch', '#hw-col-count', '#hw-margin-l', '#hw-margin-r'].forEach(
    (sel) => $(sel).addEventListener('input', () => {
      drawPaperCanvas();
      scheduleSessionSave();
    })
  );
  $('#hw-photo-file').addEventListener('change', (event) => {
    const file = event.target.files && event.target.files[0];
    event.target.value = '';
    if (file) analyzePhoto(file);
  });
  $('#hw-paper-select').addEventListener('change', (event) => {
    const id = event.target.value;
    if (id) loadPaperById(id);
  });
  $('#hw-paper-save').addEventListener('click', savePaper);
  $('#hw-paper-delete').addEventListener('click', deletePaper);
  $('#hw-to-write').addEventListener('click', () => hwStep('write'));

  // write
  $('#hw-kit-select').addEventListener('change', async (event) => {
    HW.kitId = event.target.value;
    await loadKitDetail();
    updateWriteStatus();
    scheduleSessionSave();
  });
  $('#hw-kit-new').addEventListener('click', newKit);
  $('#hw-kit-del').addEventListener('click', deleteKit);
  $('#hw-kit-export').addEventListener('click', exportKitBackup);
  $('#hw-kit-import').addEventListener('change', (event) => {
    const file = event.target.files && event.target.files[0];
    event.target.value = '';
    if (file) importKitBackup(file);
  });
  $('#hw-font-export').addEventListener('click', exportFont);
  $('#hw-chars-extract').addEventListener('click', extractChars);
  $('#hw-chars-ascii').addEventListener('click', addCommonChars);
  $('#hw-stroke').addEventListener('input', () => {
    HW.stroke = hwInt('#hw-stroke', 55);
    $('#hw-stroke-value').textContent = String(HW.stroke);
    renderGlyphCanvas();
  });
  $('#hw-undo').addEventListener('click', undoStroke);
  $('#hw-clear').addEventListener('click', clearChar);
  $('#hw-skip').addEventListener('click', skipChar);
  $('#hw-done-char').addEventListener('click', finishVariant);
  // keyboard: Enter = done, Esc = clear, Backspace (no ink) = undo
  document.addEventListener('keydown', (event) => {
    const tag = (event.target && event.target.tagName) || '';
    if (/^(INPUT|TEXTAREA|SELECT)$/.test(tag)) return;
    const panel = document.querySelector('.hw-panel[data-panel="write"]');
    if (!panel || !panel.classList.contains('active')) return;
    if (event.key === 'Enter') {
      event.preventDefault();
      finishVariant();
    } else if (event.key === 'Escape') {
      event.preventDefault();
      clearChar();
    } else if (event.key === 'Backspace' && !HW.strokes.length) {
      event.preventDefault();
      undoStroke();
    }
  });

  // glyph canvas pointer drawing
  const canvas = $('#hw-glyph-canvas');
  canvas.addEventListener('pointerdown', (event) => {
    if (!currentItem()) return;
    event.preventDefault();
    canvas.setPointerCapture(event.pointerId);
    const [x, y] = canvasPoint(event);
    HW.drawing = [pxToUpm(x, y)];
    renderGlyphCanvas();
  });
  canvas.addEventListener('pointermove', (event) => {
    if (!HW.drawing) return;
    event.preventDefault();
    const [x, y] = canvasPoint(event);
    const upm = pxToUpm(x, y);
    const last = HW.drawing[HW.drawing.length - 1];
    // skip points closer than ~0.8 px to keep the stroke data small
    const inner = HW_LOGICAL - HW_PAD * 2;
    if (Math.abs(upm[0] - last[0]) / 1000 * inner < 0.8 && Math.abs(upm[1] - last[1]) / 1000 * inner < 0.8) return;
    HW.drawing.push(upm);
    renderGlyphCanvas();
  });
  const endStroke = () => {
    if (!HW.drawing) return;
    if (HW.drawing.length >= 1) HW.strokes.push(HW.drawing);
    HW.drawing = null;
    renderGlyphCanvas();
  };
  canvas.addEventListener('pointerup', endStroke);
  canvas.addEventListener('pointercancel', endStroke);
  canvas.addEventListener('pointerleave', (event) => {
    if (event.buttons === 0) endStroke();
  });

  // layout
  $('#hw-content').addEventListener('input', () => {
    HW.content = $('#hw-content').value;
    scheduleSessionSave();
    scheduleTypeset(1100);
  });
  $('#hw-typeset').addEventListener('click', () => typeset(true));
  $('#hw-reshuffle').addEventListener('click', () => {
    HW.options.seed = Math.floor(Math.random() * 100000);
    typeset(true);
  });
  ['#hw-font-scale', '#hw-tracking', '#hw-x-offset', '#hw-y-offset', '#hw-jitter', '#hw-rotation', '#hw-align'].forEach((sel) =>
    $(sel).addEventListener('input', () => {
      readOptionsFromInputs();
      scheduleSessionSave();
      scheduleTypeset(500);
    })
  );

  // export
  $('#hw-export-pdf').addEventListener('click', exportPdf);
  $('#hw-print').addEventListener('click', printPdf);
  $('#hw-open-pdf').addEventListener('click', () => {
    if (HW.lastPdf) api('hw_open_file', HW.lastPdf);
  });
  $('#hw-reveal-pdf').addEventListener('click', () => {
    if (HW.lastPdf) api('hw_reveal', HW.lastPdf);
  });
}

window.addEventListener('pywebviewready', () => {
  // app.js 的监听先注册，state.ready 已经置好；这里等一个 tick 再拉数据
  setTimeout(() => {
    hwInit().catch((err) => console.error('handwrite init failed', err));
  }, 60);
});

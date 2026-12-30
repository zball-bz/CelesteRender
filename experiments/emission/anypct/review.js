"use strict";

// The review is a static directory. Classic scripts allow file:// use even
// when the browser prohibits fetch() and canvas reads from adjacent files.
const $ = id => document.getElementById(id);
const esc = v => String(v ?? "").replace(/[&<>"']/g, x =>
  ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"})[x]);
const num = n => Number(n).toLocaleString("zh-CN");
const pct = (a, b) => b ? (100 * a / b).toFixed(1) + "%" : "—";
const pad = (n, width=2) => String(n).padStart(width, "0");
const labels = {todo:"待核验", flag:"需修改", done:"已核验"};
const colors = {todo:"muted", flag:"bad", done:"good"};
const tag = text => `<span class="chip">${esc(text)}</span>`;
const badge = p => `<span class="chip ${p}">${p}</span>`;
const none = msg => `<div class="empty">${esc(msg)}</div>`;
const option = (value, text) => `<option value="${esc(value)}">${esc(text)}</option>`;
const options = entries => Object.entries(entries).map(([k, v]) => option(k, v)).join("");
const table = (heads, rows) => `<div class="table"><table><thead><tr>${heads.map(h => `<th>${esc(h)}</th>`).join("")}</tr></thead><tbody>${rows.join("")}</tbody></table></div>`;
const tr = (...cells) => `<tr>${cells.map(v => `<td>${v}</td>`).join("")}</tr>`;
const pages = new Map(), materials = new Map(), assets = new Map(), search = new Map();
const pageNames = new Map(), links = new Map(), repeat = new Map();
const pending = new Map(), images = new Map(), timelines = new Map();
let db, page, line, sample, packet, version, noteKey;
let notes = {}, filter = "", space = "room", pane = "problems", layout = "dual";
let tick = 0, current = 0, request = 0, timer = 0, playing = false, showLights = false;
let selected = 0, pinned = null, split = .5, assetFilter = "scene", assetQuery = "", activeIssue = -1;
let control = null;
const W = 320, H = 180, count = W * H;
const views = {
  gi:["Vulkan GI",1,"PS-RHRC · 线性 HDR，未合成 HUD、前景、擦除和原生调色。"],
  unlit:["未打光底图",2,"游戏层和背景预合成。水面三角网格按原始绘制边界剔除。"],
  back:["原始背景",3,"原生背景层，未叠加游戏世界。"],
  id:["材质 ID",12,"世界精灵优先，其次取背景；不同动画帧共享材质键。"],
  unknown:["未覆盖",12,"红：有资产归属但未分类或缺参数。橙：游戏层有像素、无可追溯精灵。"],
  terrain:["地形 ID",15,"前景 / 背景瓦片网格，含被物件遮住的部分；不含活动实体。"],
  skyId:["背景 ID",13,"背景 Backdrop 的精灵归属。"],
  frontId:["前景 ID",14,"前景 Backdrop 的精灵归属，不是原生混合结果。"],
  height:["微高度 H",5,"已有 HRT 的高度，缺少时为零。不是场景深度。"],
  normal:["法线 N",4,"从现有微高度和瓦片边缘得到的受光法线。"],
  rough:["粗糙度 R",5,"已有 HRT 的粗糙度，缺少时使用中性代理。"],
  transmit:["透射 T",5,"墙体界面透射率，或介质单像素平均透射率。"],
  e:["自发光 E",6,"仅显示已标注的可见发光贡献，独立于外投光及天空。"],
  q:["外投光 Q",7,"背面入射、表面光与动态投光合计，不重复叠加 Bloom。"],
  rear:["背面入射",16,"按背墙材料和远景区域注入输运的光；介质可阻挡它，不是直接给画面加亮。"],
  lamps:["动态投光",17,"由光源状态、载体和发光范围决定；随行泡泡离开原位时光源一起移动。"],
  surfaceQ:["表面外投光",18,"晶体、梦境边缘、玻璃等局部材料向外发射的部分。"],
  rho:["反射与散射",19,"接口显示材料反射率，体积显示单次散射反照率。"],
  direct:["直射",8,"直接输运值，含折射分量。"],
  bounce:["漫反射",9,"实际间接光回读，与直射使用相同诊断映射。"],
  flux:["折射通量",10,"经实际水面界面折射的通量标量，不再叠加到直射。"],
  occlusion:["遮挡",11,"白：高遮挡；黑：无遮挡。含移动碰撞框和角色消光。"],
  moving:["移动遮挡代理",13,"已启用碰撞的活动实体包围盒，非精确美术轮廓。"],
  open:["天空开口",11,"几何开口乘以远景透过率。背墙入射不打开天空，强度另受暗室与环境参数控制。"],
  water:["水体与界面",11,"蓝：实测曲线内的水域。白：可以入射的界面首像素。"],
  original:["原版画面",0,"游戏最终帧，含 HUD、擦除、原生调色和缩放。"],
};
function formatClock(ticks) {
  const ms = Math.floor(ticks/10000);
  return `${pad(Math.floor(ms/60000))}:${pad(Math.floor(ms/1000)%60)}.${pad(ms%1000,3)}`;
}
function notice(msg, error=false) {
  const n = $("notice");
  n.hidden = false;
  n.textContent = msg;
  n.className = error ? "error" : "";
  clearTimeout(n.timeout);
  n.timeout = setTimeout(() => n.hidden = true, error ? 18000 : 3500);
}
function fail(error) {
  pause();
  notice("读取失败：" + error.message + "。请保留 index.html 旁的完整 data 目录。", true);
  console.error(error);
}
function loadScript(path) {
  if (pending.has(path)) return pending.get(path).promise;
  let resolve, reject;
  const promise = new Promise((ok, no) => { resolve = ok; reject = no; });
  pending.set(path, {resolve, reject, promise});
  const s = document.createElement("script");
  s.src = path;
  s.dataset.file = path;
  s.onerror = () => { pending.delete(path); reject(new Error(path)); s.remove(); };
  s.onload = () => s.remove();
  document.head.append(s);
  return promise;
}
function takeRequest() {
  const path = document.currentScript.dataset.file;
  const task = pending.get(path);
  pending.delete(path);
  return task;
}
function reviewTimeline(meta) { takeRequest().resolve(meta); }
function reviewPacket(id, index, details, data) {
  const task = takeRequest();
  const image = new Image();
  image.onload = () => task.resolve({id, index, image, details, planes: new Map()});
  image.onerror = () => task.reject(new Error("无法解码 WebP 画面"));
  image.src = "data:image/webp;base64," + data;
}
function getPacket(id, i, v=version) {
  const key = `data/${v}/${id}/${i}.js`;
  if (!images.has(key)) {
    if (images.size >= 12) images.delete(images.keys().next().value);
    images.set(key, loadScript(key).then(result => {
      if (result.id !== id || result.index !== i) throw Error("画面索引不一致");
      return result;
    }).catch(error => { images.delete(key); throw error; }));
  }
  return images.get(key);
}
function getTimeline(id) {
  if (!timelines.has(id)) timelines.set(id, loadScript(`data/${version}/${id}/timeline.js`));
  return timelines.get(id);
}
function canvas() {
  const c = document.createElement("canvas");
  c.width = W; c.height = H;
  return c;
}
const scratch = canvas().getContext("2d", {willReadFrequently:true});
const layer = canvas().getContext("2d");
function plane(n, source=packet) {
  if (!source.planes.has(n)) {
    scratch.drawImage(source.image, n%4*W, Math.floor(n/4)*H, W,H,0,0,W,H);
    source.planes.set(n, scratch.getImageData(0,0,W,H).data);
  }
  return source.planes.get(n);
}
function rawId(data, i) { return data[i] + data[i+1]*256; }
function pixelIds(i) {
  return [12,13,14,15].map(p => rawId(plane(p), i));
}
function swatch(m) {
  return m ? `<i class="swatch" style="background:rgb(${m.rgb.join(",")})"></i>` : "";
}
const missing = m => ["missing","unknown","target"].includes(m.status);
function imageLayer(key, previous=null) {
  const src = previous || packet;
  const p = previous ? 1 : views[key][1];
  if ([0,1,2,3,4,6,7,8,9,10,16,17,18,19].includes(p)) {
    layer.drawImage(src.image, p%4*W, Math.floor(p/4)*H, W,H,0,0,W,H);
    return;
  }
  const buf = plane(p), pixels = layer.createImageData(W,H), data = pixels.data;
  const needBoth = key === "id" || key === "unknown";
  const back = needBoth ? plane(13) : null;
  const art = key === "unknown" ? plane(2) : null;
  const crest = key === "water" ? plane(14) : null;
  const channel = {height:0,rough:1,transmit:2,occlusion:0,open:1,moving:2}[key];
  for (let i=0;i<count*4;i+=4) {
    data[i+3] = 255;
    if (channel !== undefined) {
      data[i] = data[i+1] = data[i+2] = buf[i+channel];
    } else if (key === "water") {
      if (crest[i+2]) data[i] = data[i+1] = data[i+2] = 255;
      else if (buf[i+2]) {data[i] = 24; data[i+1] = 133; data[i+2] = 212;}
    } else {
      const id = rawId(buf,i) || (needBoth && buf[i+2] < 16 && rawId(back,i));
      const m = materials.get(key === "terrain" ? id : assets.get(id)?.mid);
      if (key === "unknown") {
        if (!rawId(buf,i) && buf[i+2] >= 16) {
          data[i] = 254; data[i+1] = 174; data[i+2] = 78;
        } else if (m && missing(m)) {
          data[i] = 145 + .42 * art[i]; data[i+1] = .27 * art[i+1]; data[i+2] = 67 + .4 * art[i+2];
        } else {
          data[i] = art[i]*.34; data[i+1] = art[i+1]*.34; data[i+2] = art[i+2]*.34;
        }
      } else if (m) {
        data[i] = m.rgb[0]; data[i+1] = m.rgb[1]; data[i+2] = m.rgb[2];
      }
    }
  }
  layer.putImageData(pixels,0,0);
}
function pointMarks(ctx) {
  ctx.lineWidth = 1;
  for (const s of packet.details.lights) {
    const x = Math.floor(s.x)+.5, y = Math.floor(s.y)+.5;
    ctx.beginPath();
    if (s.kind === "vertex") {
      ctx.strokeStyle = "#65ffe4";
      ctx.arc(x, y, 4, 0, Math.PI*2);
    } else {
      ctx.strokeStyle = "#ffbf52";
      ctx.moveTo(x-2,y);ctx.lineTo(x+2,y);ctx.moveTo(x,y-2);ctx.lineTo(x,y+2);
    }
    ctx.stroke();
  }
  for (const q of sample.metrics.casts || []) {
    if (["follow","inferred","bloom"].includes(q.via)) {
      ctx.strokeStyle = "#cf9dff";
      ctx.strokeRect(Math.floor(q.x)-3.5, Math.floor(q.y)-3.5, 7, 7);
    }
  }
}
function draw() {
  if (!packet || !sample) return;
  const native = page.chapter === "UI", key = native ? "original" : $("view").value;
  const mode = native ? "single" : layout;
  $("pictures").className = mode;
  const left = $("leftView").value;
  const leftTitle = left === "pinned" ? "留档 GI" : left === "control" ? "基线 GI" : views[left][0];
  const showOld = left === "control" ? control : left === "pinned" && pinned;
  const a = $("a").getContext("2d"), b = $("b").getContext("2d");
  if (mode !== "single") {
    imageLayer(showOld ? "gi" : views[left] ? left : "original", showOld || null);
    a.drawImage(layer.canvas,0,0);
    $("captionA").textContent = leftTitle + (left === "control" ? " · " + db.summary.comparison.version.slice(0,8)
      : showOld ? " · 留档基准" : left === "original" ? " · 含原生合成" : "");
  }
  imageLayer(key);
  b.drawImage(layer.canvas,0,0);
  if (mode === "split") {
    const x = Math.round(split*W);
    if (x>0) b.drawImage($("a"),0,0,x,H,0,0,x,H);
    b.fillStyle = "#e4f3ed"; b.fillRect(x,0,1,H);
  }
  $("captionB").textContent = (mode === "split" ? leftTitle + "   /   " : "") + views[key][0] +
    (key === "gi" ? " · PS-RHRC 诊断" : native ? " · " + sample.time.scene : "");
  if (!native && key !== "original") {
    if (showLights) pointMarks(b);
    if (selected) {
      const binding = assets.get(selected);
      const planeId = {world:12, back:13, front:14}[binding?.layer];
      if (planeId) {
        const ids = plane(planeId);
        b.fillStyle = "#6fffd985";
        for (let i=0;i<count;i++) if (rawId(ids,i*4) === selected) b.fillRect(i%W, Math.floor(i/W),1,1);
      }
    }
  }
  $("pixel").textContent = views[key][2];
}
function inspectPixel(e, pick) {
  if (!packet || page.chapter === "UI" || $("view").value === "original") return;
  const r = $("b").getBoundingClientRect();
  const x = Math.floor((e.clientX-r.left)*W/r.width), y = Math.floor((e.clientY-r.top)*H/r.height);
  if (x<0 || x>=W || y<0 || y>=H) return;
  const [world, back, front, grid] = pixelIds((y*W+x)*4);
  const mode = $("view").value;
  const id = mode === "frontId" ? front : mode === "skyId" ? back :
    world || (plane(12)[(y*W+x)*4+2] < 16 ? back : 0);
  const a = assets.get(id), m = materials.get(a?.mid), t = materials.get(grid);
  const label = a ? `${swatch(m)}<b>${esc(m.key)}</b> · #${id} ${esc(a.owner)} · ${esc(a.path)}` : "无精灵归属";
  const origin = packet.details.offset;
  $("pixel").innerHTML = `<code>${x},${y} / 世界 ${origin[0]+x},${origin[1]+y}</code> ${label} ${t ? " · 地形 " + esc(t.key) : ""}`;
  if (pick) {
    pause();
    if (mode === "terrain" && t) selectMaterial(t.key);
    else if (id) selectAsset(id);
  }
}


function statusOf(key) {
  const mark = notes[key];
  if (mark?.status === "done" && mark.checked !== version) return "todo";
  return mark?.status || "todo";
}
const pageKey = p => `visit:${p.chapter}/${p.room}/${p.occurrence}`;
function refKey(issue) { return "issue:" + issue.key; }
function save() {
  try { localStorage.setItem(noteKey, JSON.stringify(notes)); }
  catch { notice("本地存储不可用，请在离开前导出审阅记录。",true); }
  progress();
}
function progress() {
  const v = db.pages.filter(p => p.chapter !== "UI");
  $("progress").textContent = `已核验 ${v.filter(p => statusOf(pageKey(p)) === "done").length} / ${v.length} 段`;
}
function annotation(key, data) {
  if (data.status) data.checked = version;
  notes[key] = {...notes[key], ...data, updated:new Date().toISOString()};
  save();
}
function noteForm(key) {
  const mark = notes[key] || {};
  const stale = mark.status === "done" && mark.checked !== version;
  return `<div class="note" data-record="${esc(key)}"><div class="flex">
    ${Object.entries(labels).map(([code,label]) => `<button data-state="${code}" class="${statusOf(key) === code ? "active" : ""}">${label}</button>`).join("")}
    <span class="minor">${stale ? "旧版本已核验，当前版本待复查 · " : ""}${mark.updated ? "上次记录 " + new Date(mark.updated).toLocaleString() : "修改自动保存到本浏览器"}</span>
    </div><textarea placeholder="记录需要补的材质、误判原因、修复方法或验收结论…" aria-label="批注">${esc(mark.text)}</textarea></div>`;
}
function backup() {
  const json = JSON.stringify({schema:1, route:db.pin.route, survey:db.digest, version, notes},null,2);
  const url = URL.createObjectURL(new Blob([json],{type:"application/json"}));
  const a = document.createElement("a");
  a.href = url; a.download = "anypct-review-" + new Date().toISOString().slice(0,10) + ".json";
  a.click(); setTimeout(() => URL.revokeObjectURL(url),2000);
}
async function restore(file) {
  if (!file) return;
  try {
    const data = JSON.parse(await file.text());
    if (data.schema !== 1 || data.route !== db.pin.route || !data.notes || typeof data.notes !== "object")
      throw Error("记录来自不同的路线或格式");
    const accept = new Set([...db.pages.map(pageKey), ...db.issues.map(refKey)]);
    const valid = {};
    for (const [k, n] of Object.entries(data.notes)) {
      if (!accept.has(k)) continue;
      if (!n || (n.status && !Object.hasOwn(labels,n.status)) ||
          (n.text !== undefined && typeof n.text !== "string")) throw Error("无效的审阅项");
      const mark = {text:n.text || "", status:n.status || "todo", updated:n.updated, checked:n.checked || data.version};
      const old = n.before;
      if (old && old.digest === db.digest && /^[0-9a-f]{16}$/.test(old.version) &&
          Number.isInteger(old.index) && Number.isInteger(old.id) && Number.isInteger(old.frame))
        mark.before = old;
      valid[k] = mark;
    }
    if (Object.keys(valid).some(k => notes[k]) && !confirm("导入会覆盖同名批注。继续吗？")) return;
    notes = {...notes, ...valid}; save(); renderRooms();
    if (space === "issues") drawIssues();
    if (page) { header(); detail(); }
    notice("已导入 " + Object.keys(valid).length + " 条审阅记录。");
  } catch (err) { notice("无法导入：" + err.message,true); }
}
function filteredRooms() {
  const word = $("searchRoom").value.trim().toLowerCase(), k = $("roomFilter").value;
  return db.pages.filter(p => {
    if (filter && p.chapter !== filter || !search.get(p.id).includes(word)) return false;
    if (k === "risk") return p.riskSamples;
    if (k === "baseline") return p.prior?.before;
    if (k === "tile") return p.issues.some(i => db.issues[i].kind === "tile");
    if (k === "wet") return p.wetSamples;
    if (k === "world") return p.chapter !== "UI";
    if (k === "again") return p.occurrence>1;
    if (k) return statusOf(pageKey(p)) === k;
    return true;
  });
}
function renderRooms(scroll=false) {
  const list = filteredRooms();
  $("roomCount").textContent = list.length + " 段";
  document.querySelectorAll("[data-chapter]").forEach(b => b.classList.toggle("active",b.dataset.chapter === filter));
  let last = "";
  $("roomList").innerHTML = list.map(p => {
    const status = statusOf(pageKey(p));
    const h = last !== p.chapter ? `<div class="sectionName">${p.chapter} · ${esc(db.areas[p.chapter])}</div>` : "";
    last = p.chapter;
    const title = pageNames.get(p.id);
    const hint = p.riskSamples ? badge("P0") : p.prior?.before ? '<small class="warn">复查</small>'
      : p.wetSamples ? '<small class="good">水</small>' : "";
    return h + `<button data-page="${p.id}" class="roomItem ${page?.id === p.id ? "active" : ""}" title="${esc(title)} · ${p.rawStart}–${p.rawEnd}">
      <span class="num">${pad(p.ordinal+1,3)}</span><span class="name">${esc(title)}</span>${hint}
      <span class="status ${status}" aria-label="${labels[status]}"></span></button>`;
  }).join("") || none("找不到匹配的房间");
  if (scroll) $("roomList").querySelector(".active")?.scrollIntoView({block:"nearest",inline:"nearest"});
}
function header() {
  const ui = page.chapter === "UI", status = statusOf(pageKey(page));
  const related = repeat.get(page.id) || [];
  const occurrence = related.length < 2 ? tag("第 1 次进入") :
    `<select id="repeat" aria-label="同房间的其他访问">${related.map(id=>option(id,"第 "+pages.get(id).occurrence+" 次进入 / 共 "+related.length+" 次")).join("")}</select>`;
  $("roomHeader").innerHTML = `<div class="pageTitle">
    <span class="crumb">${page.chapter} · ${esc(db.areas[page.chapter])}</span>
    <h1>${esc(ui ? pageNames.get(page.id) : page.room)}</h1>
    ${ui ? "" : occurrence} <span class="minor mono">${page.rawStart}–${page.rawEnd}</span>
    </div><div class="flex"><button data-pane="notes" class="${colors[status]}">${labels[status]}</button>
    <div class="group"><button data-step="-1" title="上一段 [">上一段</button><button data-step="1" title="下一段 ]">下一段</button></div></div>`;
  const before = notes[pageKey(page)]?.before;
  if ($("repeat")) {
    $("repeat").value = page.id;
    $("repeat").onchange = e=>openPage(+e.target.value);
  }
  $("leftView").querySelector('[value="pinned"]').disabled = !(before?.digest === db.digest && before?.id === page.id);
  for (const id of ["view","leftView","toggleLight","layouts"]) $(id).hidden = ui;
}
function movePage(delta) {
  const list = filteredRooms();
  let i = list.findIndex(p => p.id === page.id);
  const dest = list[i+delta];
  if (i >= 0 && dest) openPage(dest.id);
  else notice("已经到当前筛选范围的边界。");
}
function selectTab(key) {
  pause();
  space = key;
  for (const s of ["room","library","issues","coverage"]) $(s).hidden = s !== key;
  document.querySelectorAll("[data-tab]").forEach(b => b.classList.toggle("active",b.dataset.tab===key));
  if (key === "issues") drawIssues();
  if (key === "library") drawLibrary();
  if (key === "coverage") coverage();
  window.scrollTo(0,0);
}
function nearest(f) {
  return line.shots.reduce((a, s) => Math.abs(f - s.frame) < Math.abs(f - a.frame) ? s : a).index;
}
function setAnchor() {
  const hash = `#v=${page.id}&i=${current}` + ($("leftView").value === "control" ? "&compare=1" : "");
  const url = new URL(location.href);
  url.hash = hash;
  try { history.replaceState(null,"",url.href); } catch { /* Some file:// viewers cannot update history. */ }
}
async function openPage(id, opts={}) {
  if (!pages.has(id)) return;
  pause();
  const token = ++request;
  page = pages.get(id);
  line = packet = sample = pinned = control = null;
  current = 0; selected = 0; assetQuery = "";
  if ($("leftView").value === "pinned") $("leftView").value = "original";
  if (db.summary.comparison && (opts.compare || $("roomFilter").value === "baseline")) {
    $("leftView").value = "control";
    $("view").value = "gi";
    setLayout("dual");
  }
  if (!filteredRooms().includes(page)) {
    filter = ""; $("searchRoom").value = ""; $("roomFilter").value = "";
  }
  if (space !== "room") selectTab("room");
  if (opts.issue !== undefined) pane = "problems";
  if (opts.asset) pane = "assets";
  header(); renderRooms(true);
  document.querySelector(".work").scrollTop = 0;
  $("facts").textContent = "正在读取时间线…";
  $("details").textContent = "";
  delete $("details").dataset.page;
  $("inspection").textContent = "";
  document.title = pageNames.get(id) + " · 材质审阅";
  try {
    const data = await getTimeline(id);
    if (token !== request) return;
    if (data.id !== id || data.shots.length !== page.samples) throw Error("时间线长度不符");
    line = data;
    $("seek").max = line.shots.length - 1;
    $("frameJump").min = page.rawStart;
    $("frameJump").max = page.rawEnd;
    const scale = 100/Math.max(1, page.samples-1);
    $("markers").innerHTML = line.events.map(([i]) => `<i style="left:${scale*i}%"></i>`).join("") +
      line.shots.filter(s => s.prior?.risk).map(s => `<i class="oldrisk" style="left:${scale*s.index}%;width:${Math.max(.2,scale)}%"></i>`).join("") +
      line.shots.filter(s => s.risk).map(s => `<i class="risk" style="left:${scale*s.index}%;width:${Math.max(.2,scale)}%"></i>`).join("");
    const def = $("roomFilter").value === "baseline" && page.prior ? page.prior.index : page.default;
    const dest = opts.index ?? (opts.frame != null ? nearest(opts.frame) : def);
    if (!await seek(dest)) return;
    if (opts.asset) selectAsset(opts.asset);
    if (opts.issue !== undefined) inspectIssue(opts.issue,opts.occurrence);
  } catch (err) { if (token === request) fail(err); }
}
function showFacts() {
  const t = sample.time, g = packet.details.scene, m = sample.metrics;
  const labels = db.flags.filter((_,i) => t.flags & (1<<i));
  const at = (k,v) => `<span>${k} <strong>${esc(v)}</strong></span>`;
  let html = at("IGT",formatClock(t.fileTicks)) + at("步",sample.step) + at("更新",sample.serial) +
    at("输入",t.input ? t.input+":"+t.line : "—");
  if (g) {
    html += at("相机",`${(+t.cameraX).toFixed(1)}, ${(+t.cameraY).toFixed(1)}`) +
      at("缩放",(+t.zoom).toFixed(2)+"×") + at("调色",g.grade || "none") +
      at("开口",pct(m.open,count)) + at("E / Q",`${m.emit} / ${m.power} px`);
    if (sample.dream) labels.push("梦境");
    if (sample.dark) labels.push("暗室");
    if (page.chapter === "3A" && (g.flags.some(k=>k.startsWith("oshiro_clutter")) || page.room === "09-b")) {
      labels.push("已清理 " + g.flags.filter(k=>k.startsWith("oshiro_clutter_cleared_")).length + " / 3");
    }
    if (m.wet) labels.push("水体 " + pct(m.wet,count));
    if (m.skipped.length) labels.push("未投影光源 " + m.skipped.length);
    if (sample.risk) html += badge("P0") + `<span class="bad">暗部候选 ${pct(m.lost,m.useful)}</span>`;
    if (sample.prior && $("leftView").value === "control") {
      html += at("亮度均值", `${sample.prior.mean} → ${m.new}`);
      if (sample.prior.risk) html += at("近黑占比", `${pct(sample.prior.lost,m.useful)} → ${pct(m.lost,m.useful)}`);
    }
    if (t.flags || +t.zoom !== 1 || g.pad !== 0) labels.push("原生合成可能不对齐");
  }
  $("facts").innerHTML = html + labels.map(tag).join("");
  if ($("sessionFlags")) $("sessionFlags").textContent = (g?.flags || []).join(" · ") || "无会话标记";
}
async function seek(index) {
  if (!line) return false;
  const i = Math.min(line.shots.length-1,Math.max(0,Math.round(index)));
  if (!Number.isFinite(i)) return false;
  current = i;
  const token = ++request;
  $("seek").value = i;
  const before = notes[pageKey(page)]?.before;
  if ($("leftView").value === "pinned" && i !== before?.index) $("leftView").value = "original";
  try {
    const pair = $("leftView").value === "control" && page.chapter !== "UI";
    const [next, previous] = await Promise.all([getPacket(page.id,i),
      pair ? getPacket(page.id,i,db.summary.comparison.version) : null]);
    if (token !== request) return false;
    packet = next;
    control = previous;
    sample = line.shots[i];
    $("frameNumber").textContent = `${i+1} / ${line.shots.length}`;
    $("frameJump").value = sample.frame;
    draw(); showFacts(); setAnchor(); detail();
    for (let n=i+1;n<=Math.min(line.shots.length-1,i+2);n++) {
      getPacket(page.id,n).catch(() => {});
      if (pair) getPacket(page.id,n,db.summary.comparison.version).catch(() => {});
    }
    return true;
  } catch (err) { if (token === request) fail(err); return false; }
}
function pause() {
  playing = false; tick++;
  clearTimeout(timer); $("play").textContent = "▶";
}
async function togglePlay() {
  if (playing) { pause(); return; }
  if (!line || line.shots.length < 2) return;
  if (current === line.shots.length-1 && !await seek(0)) return;
  playing = true; $("play").textContent = "Ⅱ";
  const run = ++tick;
  let deadline = performance.now();
  function advance() {
    if (run !== tick) return;
    if (current+1 >= line.shots.length) { pause(); return; }
    deadline += Math.max(1,line.shots[current+1].step - line.shots[current].step) * 1000 / (60 * +$("speed").value);
    timer = setTimeout(async () => {
      if (run !== tick) return;
      if (await seek(current+1)) advance();
      else if (run === tick) pause();
    }, Math.max(0,deadline-performance.now()));
  }
  advance();
}
function jump(n) { pause(); seek(n); }
function setLayout(mode) {
  layout = mode;
  document.querySelectorAll("[data-mode]").forEach(b => b.classList.toggle("active",b.dataset.mode === mode));
  $("leftView").disabled = mode === "single";
  draw();
}
async function previousGI() {
  const mark = notes[pageKey(page)]?.before;
  if (!mark || mark.digest !== db.digest || page.id !== mark.id || line.shots[mark.index]?.frame !== mark.frame) {
    notice("需要同一次采集、同一帧的修复前留档。",true); return;
  }
  pause();
  const id = page.id;
  try {
    const before = await getPacket(id,mark.index,mark.version);
    if (id !== page.id || !await seek(mark.index)) return;
    pinned = before;
    $("leftView").value = "pinned"; $("view").value = "gi";
    setLayout("dual");
    if (version === mark.version) notice("当前仍是同一版本，尚无修复后的新画面。");
  } catch (err) { $("leftView").value = "original"; fail(err); }
}


function assetName(a) { return `#${a.id} · ${a.owner || a.layer} · ${a.path}`; }
function spot(i, which) {
  const issue = db.issues[i], hit = issue.occurrences[which];
  return `<button data-jump="${i}" data-hit="${which}" title="TAS ${hit.first}–${hit.last}">${esc(pageNames.get(hit.id))} · ${hit.first}</button>`;
}
function openOccurrence(i, j) {
  const issue = db.issues[i], hit = issue.occurrences[j];
  if (hit.owner) {
    showLights = true;
    $("toggleLight").setAttribute("aria-pressed",true);
  }
  $("view").value = "gi";
  openPage(hit.id, {index:hit.example, frame:hit.first, issue:i, occurrence:j});
}
function issueText(i, j=null) {
  const issue = db.issues[i];
  const hit = j == null ? null : issue.occurrences[j];
  const evidence = hit && hit.aid ? assets.get(hit.aid) : null;
  let html = `<div class="between"><div class="flex">${badge(issue.priority)}
    <strong>${esc(issue.title)}</strong>${tag(db.kinds[issue.kind])}
    <code>${esc(issue.key)}</code></div><button data-close="1">收起</button></div>
    <p>${esc(issue.reason)} ${esc(issue.action)}</p>`;
  if (hit) {
    html += `<p>TAS ${hit.first}–${hit.last} · ${hit.ratio != null ? "风险峰值 " + pct(hit.ratio,1) :
      hit.pixels != null ? "采样累计 " + num(hit.pixels) + " 像素" : num(hit.count) + " 条更新"}
      ${evidence ? `<button class="link" data-asset="${evidence.id}">${esc(assetName(evidence))}</button>` : ""}
      ${hit.example == null && (evidence || hit.owner) ? " · 仅有逐帧记录，定位到最近采样" : ""}</p>`;
  }
  html += `<details ${issue.occurrences.length <= 6 ? "open" : ""}>
    <summary>影响 ${issue.visits} 次访问 · ${issue.occurrences.length} 个出现范围</summary>
    <div class="pillbox">${issue.occurrences.map((h,n) => spot(i,n)).join("")}</div></details>`;
  return html;
}
function inspectIssue(i, j=null) {
  const issue = db.issues[i];
  if (!issue) return;
  if (j == null) j = issue.occurrences.findIndex(o=>o.id === page.id);
  if (j < 0) return;
  selected = 0; draw();
  $("inspection").innerHTML = issueText(i,j) + `<details><summary>该共享问题的批注 · ${labels[statusOf(refKey(issue))]}</summary>
      ${noteForm(refKey(issue))}</details>`;
}
function selectMaterial(key, aid=0) {
  const m = db.registry.materials[key];
  if (!m) return;
  pause();
  selected = aid;
  const a = assets.get(aid);
  const hit = a && page.visible[a.id], drawn = a && page.bindings[a.id];
  const used = links.get(key) || [];
  const h = m.hrt;
  const status = db.registry.statuses[m.status];
  const issue = db.issues.findIndex(v => v.material === key);
  let html = `<div class="between"><div class="flex">${swatch(m)}<strong>${esc(m.label)}</strong><code>M${m.id} / ${esc(key)}</code>
     <span class="${missing(m) ? "warn" : "good"}">${esc(status)}</span></div><button data-close="1">取消选择</button></div>`;
  if (a) {
    html += `<p><code>${esc(assetName(a))}</code> · ${a.source} · ${a.layer} · ${a.rect[2]}×${a.rect[3]}</p>`;
    if (drawn) html += `<p>本段提交 ${drawn[3]} 次 / ${drawn[2]} 条更新，首末帧 ${drawn[0]}–${drawn[1]}。
      ${hit ? `命中 ${hit[0]} 个采样 · <button class="link" data-sample="${hit[3]}">最大面积 ${num(hit[2])} px ↗</button>` :
      `没有掩码证据 · <button class="link" data-sample="${nearest(drawn[0])}">最近采样 ↗</button>`}</p>`;
  }
  if (h) html += `<p>HRT · ${esc(h.pattern)}　粗糙度 ${h.rough}　透射 ${m.transmission}　起伏 ${h.relief}　微结构 ${h.micro}　入射深度 ${m.skin} px</p>`;
  if (m.optical) html += `<p>${opticalInfo(m.optical)}</p>`;
  if (m.rear) html += `<p>背墙入射 · ${m.rear.diffuse.join(" / ")} · ${esc(m.rear.pattern)}</p>`;
  if (m.plate) html += `<p>${plateInfo(m.plate)}</p>`;
  if (m.light) html += `<p>实验光源 · E ×${m.light.radiant}　Q ${m.light.power}　半径 ${m.light.radius} px　RGB ${m.light.color.join(" / ")}</p>`;
  if (issue >= 0 && page.issues.includes(issue)) html += `<button class="link" data-inspect="${issue}">查看待核验项 →</button> ${esc(db.issues[issue].action)}`;
  if (used.length) html += `<details ${used.length <= 8 ? "open" : ""}><summary>同材质涉及 ${used.length} 次访问</summary>
    <div class="pillbox">${used.map(id=>`<button data-related="${id}" data-mat="${m.id}">${esc(pageNames.get(id))}</button>`).join("")}</div></details>`;
  $("inspection").innerHTML = html;
  draw();
}
function selectAsset(aid) {
  const a = assets.get(aid);
  if (a) selectMaterial(a.key,aid);
}
function related(id, mid) {
  const p = pages.get(id);
  const candidates = Object.keys(p.bindings).map(Number).filter(i => assets.get(i).mid === mid);
  const idOf = candidates.sort((a,b)=>(p.visible[b]?.[2]||0)-(p.visible[a]?.[2]||0))[0];
  if (!idOf) openPage(id).then(()=>selectMaterial(materials.get(mid).key));
  else openPage(id,{asset:idOf, index:p.visible[idOf]?.[3], frame:p.bindings[idOf][0]});
}
function problemList() {
  const items = page.issues;
  if (!items.length) return none(page.chapter === "UI" ? "原生菜单与幕间只核对画面与时间，不分配关卡材质。" : "本次访问未检出规则缺口，仍需人工核验。");
  return `<p class="minor">共 ${items.length} 项。自动规则负责定位，不代表画面已判定失败。点击名称看证据和受影响房间。</p>` +
    items.map(i => {
      const issue = db.issues[i];
      const hits = issue.occurrences.flatMap((o,k) => o.id === page.id ? [k] : []);
      return `<div class="entry">${badge(issue.priority)}
        <div><button class="link" data-inspect="${i}">${esc(issue.title)}</button><br>
        <span class="minor">${db.kinds[issue.kind]} · ${issue.visits} 段 · ${labels[statusOf(refKey(issue))]}</span></div>
        <span class="desc minor">${esc(issue.reason)} ${esc(issue.action)}</span>
        <div>${hits.map(j=>`<button data-jump="${i}" data-hit="${j}">${issue.occurrences[j].first} ↗</button>`).join(" ")}</div></div>`;
    }).join("");
}
function assetRows() {
  const rows = [];
  const chars = assetQuery.trim().toLowerCase();
  const candidates = Object.keys(page.bindings).map(Number);
  candidates.sort((a,b)=>(page.visible[b]?.[1] || 0) - (page.visible[a]?.[1] || 0));
  for (const id of candidates) {
    const a = assets.get(id), m = materials.get(a.mid);
    const vis = page.visible[id], span = page.bindings[id];
    if (assetFilter === "scene" && !["world","back","front"].includes(a.layer)) continue;
    if (assetFilter === "live" && !packet.details.draws[id]) continue;
    if (assetFilter === "seen" && !vis || assetFilter === "gap" && !missing(m)) continue;
    if (chars && !(assetName(a)+" "+m.key+" "+m.label).toLowerCase().includes(chars)) continue;
    rows.push(tr(`<button class="link" data-asset="${id}">${swatch(m)}${esc(m.key)}</button>`,
      `<span class="mono">#${id}</span> ${esc(a.owner)}<br><small>${esc(a.path)}</small>`,
      esc(a.layer), `${span[0]}–${span[1]}<br><small>${num(span[3])} 次提交</small>`,
      vis ? `<button data-pick="${id}" class="link">${vis[0]} 帧 / ${num(vis[1])} px ↗</button>` : "—",
      `<small class="${missing(m)?"warn":""}">${db.registry.statuses[m.status]}</small>`));
  }
  $("assetRows").innerHTML = rows.length ? table(["材质键","绑定 / 贴图","层","首末 TAS 帧","掩码命中 / 累计像素","当前状态"],rows) : none("没有匹配记录");
}
function assetList() {
  const tiles = page.materialKeys.filter(k=>db.registry.materials[k].kind === "tile");
  const chips = tiles.map(k => {
    const m = db.registry.materials[k];
    return `<button data-material="${m.id}" class="${m.hrt ? "" : "warn"}">${swatch(m)}${esc(k)} · ${esc(m.label)}</button>`;
  }).join("");
  return `<div class="pillbox">${chips}</div>
    <div class="flex"><input id="searchAsset" type="search" style="flex:1" aria-label="筛选资产" placeholder="本段资产、实体、材质键…" value="${esc(assetQuery)}">
    <select id="assetFilter" aria-label="资产范围">${options({scene:"关卡三层",seen:"采样命中",gap:"待补参数",live:"本帧提交",all:"所有层（含 HUD）"})}</select></div>
    <div id="assetRows"></div>`;
}
function lights() {
  const d = packet.details, m = sample.metrics;
  const applied = m.casts || [];
  const via = {vertex:"实测锚点",follow:"跟随泡泡",inferred:"随行精灵推断",bloom:"灯具锚点"};
  const rows = d.lights.map(s => {
    const color = [0,8,16].map(k => (s.rgba >>> k)&255).join(",");
    const profile = db.registry.emitters[s.owner];
    const reason = m.skipped?.find(pair=>pair[0]===s.id);
    const q = applied.find(q=>q.id === s.id && (s.kind === "bloom") === (q.via === "bloom"));
    const mode = q ? (profile ? via[q.via] : "半径代理") : s.kind === "bloom" ? "仅观测" :
      reason ? (reason[1] === "halo" ? "超出外沿" : "代理内遮挡") : "状态关闭";
    return tr(`<i class="swatch" style="background:rgb(${color})"></i>${esc(s.owner)} #${s.id}`,
      esc(s.kind), `${s.x.toFixed(1)}, ${s.y.toFixed(1)}`,s.alpha.toFixed(2),`${s.start}–${s.end}`,mode);
  });
  const instances = d.instances.map(s=>tr(esc(s.kind)+" #"+s.id, `${s.x.toFixed(1)}, ${s.y.toFixed(1)}`,
    esc(s.anim||"—"),s.index ?? "—",s.sprites,s.collide ? "是" : "否",s.active ? "是" : "否"));
  const sources = Object.entries(page.lights).map(([k,span])=>`<button data-sample="${page.lightExample[k] ?? nearest(span[0])}">${esc(k)} · ${span[2]} 帧${page.lightExample[k] == null ? " · 仅记录":""}</button>`).join("");
  const projected = applied.map(q=>tr(esc(q.owner)+" #"+q.id+(q.variant ? " · "+esc(q.variant) : ""),
      via[q.via],q.x.toFixed(1)+", "+q.y.toFixed(1),
      q.rgb.map(v=>v.toFixed(2)).join(" / ")));
  return `<h3>实际投光 · ${applied.length}</h3>
    <p class="minor">坐标相对 320×180 视口，含 64 px 外沿。灯具仅借用 Bloom 锚点，不重复注光。紫框标出修正后的 Q 位置。</p>
    ${projected.length ? table(["投光体","定位","应用位置","线性功率 RGB"],projected) : none("本采样无动态投光")}
    <h3>原始光源记录 · ${d.lights.length}</h3>
    ${rows.length ? table(["来源","类型","位置","强度 α","半径 px","投光解释"],rows) : none("本采样无光源")}
    <details><summary>本段观测到的光源类别</summary><div class="pillbox">${sources}</div></details>
    <h3>本帧实例 · ${d.instances.length}</h3>
    ${instances.length ? table(["实例","位置","动画","序号","精灵提交","碰撞","活动"],instances) : ""}
    <details><summary>原始状态、光源与光学界面</summary><pre style="overflow:auto">${esc(JSON.stringify({
      scene:d.scene, lights:d.lights, bodies:d.water, moving:d.moving, layers:d.objects, metrics:m
    },null,2))}</pre></details>`;
}
function stateRanges() {
  const rows = [];
  const word = $("traceSearch").value.trim().toLowerCase();
  const target = $("traceKind").value;
  for (const [k, intervals] of Object.entries(line.ranges)) {
    if (target && !k.startsWith(target+":") || word && !k.toLowerCase().includes(word)) continue;
    for (const [f,end,i,j,n] of intervals) {
      if ($("onlyLogs").checked && i>=0) continue;
      const jump = i<0 ? nearest(f) : i;
      const count = i<0 ? "仅记录 · 定位附近" : `${j-i+1} 个采样`;
      rows.push({f,html:tr(`<code>${esc(k)}</code>`, `${f}–${end}`, n,
        `<button class="link ${i<0?"warn":""}" data-sample="${jump}">${count} ↗</button>`)});
    }
  }
  $("ranges").innerHTML = rows.length ? table(["连续状态","TAS 帧范围","更新数","证据"],rows.sort((a,b)=>a.f-b.f).map(r=>r.html)) : none("没有匹配的区间");
}

function events() {
  const states = Object.entries(page.states).map(([k,s]) => `<button data-sample="${nearest(s[0])}" title="TAS ${s[0]}–${s[1]}">${esc(k)} · ${s[2]}</button>`);
  return `<div class="between"><h3>采样中的状态变化</h3><span class="minor">点击定位 · 幕间按原生场景分段</span></div>
    ${table(["TAS 帧","游戏时间","状态"],line.events.map(([i,n])=>tr(`<button class="link" data-sample="${i}">${line.shots[i].frame} ↗</button>`,
       formatClock(line.shots[i].time.fileTicks),esc(n))))}
    ${page.intervals ? `<h3>连续区间 · ${num(page.intervals)} 段</h3>
    <details><summary>当前采样 · 会话标记</summary><p id="sessionFlags">${esc((packet.details.scene?.flags || []).join(" · ") || "无会话标记")}</p></details>
    <p class="minor">按对象类型、动画或光源类型逐更新追踪。同一类同时出现多个实例时合并；仅记录的区间不会冒充采到的画面。</p>
    <div class="flex"><input type="search" id="traceSearch" style="flex:1" placeholder="过滤对象、动画或光源…" aria-label="搜索状态区间">
    <select id="traceKind" aria-label="状态区间类型">${options({anim:"动画",object:"对象",vertex:"VertexLight",bloom:"BloomPoint","":"全部区间"})}</select>
    <label><input type="checkbox" id="onlyLogs"> 仅记录 (${page.unsampled})</label></div><div id="ranges" class="trackRows"></div>` : ""}
    <h3>全段动画 · 实际提交时的状态</h3><p class="minor">数字是观察到该状态的更新数，跳到首帧的最近采样。极短动画可能仅在清单中出现。</p>
    <div class="pillbox">${states.join("")}</div>`;
}
function roomNotes() {
  const mark = notes[pageKey(page)]?.before;
  return `<article><h3>${esc(pageNames.get(page.id))} · 本次访问的验收记录</h3><p>每次进入独立记录；同一共享问题的处理结论请写在问题清单。</p>
    ${noteForm(pageKey(page))}
    ${page.chapter !== "UI" ? `<div class="flex"><button data-baseline="1">留作修复前</button>
      ${mark ? `<button data-compare="1">对照 TAS ${mark.frame}</button><small>留档版本 ${esc(mark.version)} · 此版本 ${version}</small>` : ""}</div>` : ""}
    </article>`;
}
function detail(force=false) {
  if (!page || !packet || !line) return;
  if (!force && $("details").dataset.page === String(page.id) && $("details").dataset.pane === pane) {
    if (pane === "lights") $("details").innerHTML = lights();
    if (pane === "assets" && assetFilter === "live") assetRows();
    return;
  }
  $("details").dataset.page = page.id;
  $("details").dataset.pane = pane;
  document.querySelectorAll("#tabs button").forEach(b=>b.classList.toggle("active",b.dataset.pane === pane));
  $("details").innerHTML = ({problems:problemList,assets:assetList,lights,events,notes:roomNotes})[pane]();
  if (pane === "assets") { $("assetFilter").value = assetFilter; assetRows(); }
  if (pane === "events" && page.intervals) stateRanges();
}


const shelf = new Map();
const families = {
  tile:"瓦片", actor:"角色", emitter:"发光实体", interface:"光学界面", dynamic:"特殊物件",
  target:"动态渲染目标", backdrop:"前景与背景", decal:"贴花", object:"其他实体", overlay:"原生特效",
  logic:"非表面", native:"原生合成"
};
let expandedMaterial = 0;

function indexLibrary() {
  for (const m of materials.values()) shelf.set(m.key,{m,ids:[],visits:new Map(),area:0});
  for (const a of assets.values()) shelf.get(a.key).ids.push(a.id);
  for (const p of pages.values()) {
    const visit = key => {
      const v = shelf.get(key).visits;
      if (!v.has(p.id)) v.set(p.id,{id:p.id,area:0,peak:0,aid:0,frame:p.rawStart});
      return v.get(p.id);
    };
    for (const key of p.materialKeys) visit(key);
    for (const [aid,range] of Object.entries(p.bindings)) {
      const a = assets.get(+aid), h = visit(a.key), hit = p.visible[aid];
      if (!h.aid) { h.aid = +aid; h.frame = range[0]; }
      if (!hit) continue;
      h.area += hit[1];
      shelf.get(a.key).area += hit[1];
      if (hit[2] > h.peak) {
        h.index = hit[3]; h.peak = hit[2]; h.aid = +aid;
      }
    }
  }
  for (const item of shelf.values()) {
    item.text = [item.m.key,item.m.label,item.m.owner,...item.ids.map(k=>assetName(assets.get(k)))].join(" ").toLowerCase();
  }
}
function opticalInfo(o) {
  const attributes = [o.label, "粗糙度 "+o.rough];
  if (o.surface) attributes.push("微结构 "+o.surface);
  if (o.ext) attributes.push("消光 "+o.ext);
  if (o.rho) attributes.push("反照率 "+o.rho.join(" / "));
  return esc(attributes.join("　"));
}
function plateInfo(o) {
  return esc(o.label+"　透过率 "+o.pass+"　远景光增益 "+o.gain);
}
function texturePanel(m) {
  const tex = db.textures?.[m.key];
  if (!tex) return "";
  const link = (file,title) => `<a class="texture" href="materials/${version}/${esc(file)}" download>
    <img src="materials/${version}/${esc(file)}" width="96" height="96" alt="${esc(m.key)} ${title}">${title} ↓</a>`;
  return `<div class="textures">${link(tex.hrt,"RGB · HRT")}${link(tex.normal,"微法线")}
    <p>32 × 32，周期采样。HRT 的红、绿、蓝通道分别存储微高度、粗糙度和透射。<br>点击下载数值图；游戏层轮廓、积雪分区与动态载体偏移在运行时处理。</p></div>`;
}
function libraryDetail(item, used) {
  const m = item.m, h = m.hrt;
  const params = [];
  if (h) params.push(`HRT：${esc(h.pattern)} · 粗糙度 ${h.rough} · 透射 ${m.transmission} · 起伏 ${h.relief} · 微结构 ${h.micro} · 入射深度 ${m.skin} px`);
  if (m.optical) params.push(opticalInfo(m.optical));
  if (m.plate) params.push(plateInfo(m.plate));
  if (m.rear) params.push("背墙入射 RGB：" + m.rear.diffuse.join(" / ") + " · " + esc(m.rear.pattern));
  if (m.rho) params.push("界面反射率 ρ ：" + m.rho.join(" / ") + (h ? "" : "（代理）"));
  if (m.light) params.push(`发光：E ×${m.light.radiant} · Q ${m.light.power} · 半径 ${m.light.radius} px · RGB ${m.light.color.join(" / ")}`);
  if (m.action) params.push(esc(db.issues.find(i=>i.material===m.key)?.action || m.action));
  const controls = used.map(h=>`<button data-material-page="${h.id}" data-mid="${m.id}">${esc(pageNames.get(h.id))}</button>`).join("");
  const paths = item.ids.map(id=>`<li><code>${esc(assetName(assets.get(id)))}</code></li>`).join("");
  return `<article><h3>${swatch(m)}${esc(m.key)} · ${esc(m.label)}</h3>
      ${texturePanel(m)}
      ${params.map(x=>`<p>${x}</p>`).join("")}
      ${paths?`<details ${item.ids.length<6?"open":""}><summary>图集或目标绑定 · ${item.ids.length}</summary><ol class="trackRows">${paths}</ol></details>`:""}
      <p>涉及的访问 · ${used.length}</p><div class="pillbox">${controls}</div></article>`;
}
function drawLibrary() {
  const word = $("matSearch").value.trim().toLowerCase();
  const kind = $("matKind").value, status = $("matStatus").value, area = $("matArea").value;
  const rows = [];
  for (const item of shelf.values()) {
    const m = item.m;
    if (kind && kind !== m.kind || status && status !== m.status || word && !item.text.includes(word)) continue;
    const used = [...item.visits.values()].filter(h => !area || pages.get(h.id).chapter === area);
    if (area && !used.length) continue;
    const peak = used.reduce((a,h) => !a || h.peak > a.peak ? h : a, null);
    const amount = area ? used.reduce((s,h)=>s+h.area,0) : item.area;
    const note = `${families[m.kind] || m.kind} · ${used.length} 段 · ${amount?num(amount)+" px":"无掩码命中"}`;
    const html = `<div class="mrow">
      <div><button class="link" data-toggle-mat="${m.id}">${swatch(m)}${esc(m.label)}</button>
        <br><code>M${m.id} · ${esc(m.key)}</code></div><small class="info">${esc(note)}</small>
      <small class="${missing(m)?"warn":"good"}">${db.registry.statuses[m.status]}</small>
      <div class="usage">${peak?`<button data-material-page="${peak.id}" data-mid="${m.id}">定位 ↗</button>`:"—"}</div></div>
      ${m.id === expandedMaterial ? libraryDetail(item,used) : ""}`;
    rows.push({amount,html});
  }
  $("matCount").textContent = rows.length + " 项";
  $("matList").innerHTML = '<div class="gloss">按采样掩码像素累计排序。章节筛选只统计该章；无掩码命中的绑定仍保留逐更新提交证据。</div>' +
    (rows.sort((a,b)=>b.amount-a.amount).map(v=>v.html).join("") || none("没有匹配的材质"));
}
async function openMaterialPage(id, mid) {
  const m = materials.get(mid), evidence = shelf.get(m.key).visits.get(id);
  $("view").value = "gi";
  await openPage(id,{index:evidence.index,frame:evidence.frame,asset:evidence.aid});
  if (page?.id===id && packet && !evidence.aid) selectMaterial(m.key);
}

function drawIssues() {
  const word = $("issueSearch").value.trim().toLowerCase(), level = $("priority").value;
  const kind = $("kind").value, area = $("area").value, state = $("reviewed").value;
  const rows = [];
  db.issues.forEach((issue,i)=>{
    if (level && issue.priority !== level || kind && issue.kind !== kind) return;
    const status = statusOf(refKey(issue));
    if (state && state !== status) return;
    const spots = issue.occurrences.filter(o=>!area || pages.get(o.id).chapter === area);
    if (!spots.length) return;
    const words = [issue.title,issue.reason,issue.action,issue.key, ...spots.map(o=>pageNames.get(o.id))].join(" ").toLowerCase();
    if (word && !words.includes(word)) return;
    const best = spots.reduce((a,b)=>(b.best || b.ratio || b.count || 0) > (a.best || a.ratio || a.count || 0) ? b : a);
    const j = issue.occurrences.indexOf(best);
    const impact = issue.pixels ? num(issue.pixels) + " px" : issue.hits ? num(issue.hits) + (issue.kind === "dark" ? " 采样" : " 帧") : "提交记录";
    rows.push(`<div class="entry">${badge(issue.priority)}
      <div><button class="link" data-issue="${i}">${esc(issue.title)}</button><br><small>${db.kinds[issue.kind]} ·
      <span class="${colors[status]}">${labels[status]}</span></small></div>
      <span class="desc minor">${esc(issue.reason)} ${esc(issue.action)}</span>
      <span class="impact minor">全程 ${issue.visits} 段<br>${impact}</span>
      <button data-jump="${i}" data-hit="${j}">定位 ↗</button></div>
      ${i === activeIssue ? `<article>${issueText(i)}${noteForm(refKey(issue))}</article>` : ""}`);
  });
  $("issueCount").textContent = rows.length + " 项";
  $("issueList").innerHTML = rows.join("") || none("没有匹配问题");
}
function compareSummary(c, all) {
  if (!c) return "";
  const links = db.pages.filter(p=>p.prior?.before || p.riskSamples).map(p=>
    `<button data-ab="${p.id}">${esc(pageNames.get(p.id))} · ${p.prior.before} → ${p.prior.after}</button>`);
  return `<article><div class="between"><h2>同帧复查 · 暗部候选</h2>
    <a href="comparison.csv" download>下载对照数据 ↗</a></div>
    <p><code>${c.version.slice(0,8)}</code> → <code>${version.slice(0,8)}</code>
    · ${c.affected} → ${all.riskVisits} 次访问 · ${c.before} → ${c.after} 个采样。
    ${c.useful ? `旧版候选的同一批有效像素中，近黑比例 ${pct(c.lostBefore,c.useful)} → ${pct(c.lostAfter,c.useful)}。` : ""}
    <br>点击房间并排复查。左侧为基线，右侧为当前 GI，按 B 切回原画。</p>
    <div class="pillbox">${links.join("")}</div>
    <p class="minor">稳定相邻采样：${num(c.stablePairs)} 对。亮度变化与原版的绝对差 P95：
    ${c.stepErrorP95.join(" → ")}（0–255）。只用于筛查，不等于通过动态验收。</p></article>`;
}
function coverage() {
  const {all,areas,uiSamples,registryStates} = db.summary;
  const pin = db.pin;
  const card = (k,n,t) => `<div><small>${k}</small><strong>${n}</strong><small>${t}</small></div>`;
  const areaRows = Object.entries(areas).map(([k,s])=>{
    const rate = pct(s.tileArea-s.missingArea,s.tileArea);
    return tr(`<button class="link" data-area="${k}">${k} · ${esc(db.areas[k])}</button>`,
      `${s.rooms} / ${s.visits}`,num(s.samples),`<div class="track"><div style="width:${rate}"></div></div>`,rate,
      esc(s.missing.join(" ") || "—"),`${s.vertexFallback} / ${s.vertex}`,
      s.riskVisits ? `<button class="link bad" data-risks="${k}">${s.riskVisits} ↗</button>` : "—", s.wetVisits);
  });
  const tiles = db.issues.map((i,n) => ({...i,n})).filter(i=>i.kind === "tile").map(i=>{
    const best = i.occurrences.reduce((a,b)=>a.best>b.best?a:b);
    return tr(`<code>${esc(i.title)}</code>`,i.visits,num(i.pixels),num(i.grid),
      `<button class="link" data-jump="${i.n}" data-hit="${i.occurrences.indexOf(best)}">${esc(pageNames.get(best.id))} ↗</button>`);
  });
  const urls = {"REPORT.md":"概览","rooms.csv":"逐房间","assets.csv":"资产绑定","lights.csv":"光源",
    "missing.csv":"问题","occurrences.csv":"出现位置","states.csv":"状态区间","samples.csv":"逐样本","registry.json":"材质库",
    "validation.json":"基线验证","coverage.json":"覆盖数据"};
  $("coverage").innerHTML = `<div class="between"><div><h1>全路线覆盖</h1>
    <p>${esc(pin.version)} · ${esc(pin.modules[1])} · <code>${pin.revision.slice(0,12)}</code> · IGT ${pin.fileTime}</p></div>
    <button data-tab="issues">查看问题清单 ↗</button></div>
    <div class="badgebar">
    ${card("房间 / 访问",all.rooms+" / "+all.visits,"含序章、磁带、B 面与尾声")}
    ${card("PS-RHRC 关卡样本",num(all.samples),"另有 "+uiSamples+" 个原生幕间样本")}
    ${card("瓦片 HRT 实验覆盖",pct(all.tileArea-all.missingArea,all.tileArea),(all.tiles-all.missing.length)+" / "+all.tiles+" 族 · 按掩码像素加权")}
    ${card("有暗部候选的访问",all.riskVisits,all.riskSamples+" 个采样 · 需人工复核")}
    </div>
    ${compareSummary(db.summary.comparison,all)}
    <h2>章节与素材缺口</h2><p>条形按分层采样命中的瓦片像素累计，不含未归属像素、贴花和 UI。覆盖意味着已有实验参数，不等于最终验收。</p>
    ${table(["章节","房间 / 访问","样本","瓦片 HRT","比例","待补 HRT","代理灯 / 全部","暗部候选","水域入镜"],areaRows)}
    ${tiles.length ? `<article><h2>先看这 ${all.missing.length} 套瓦片</h2>
    <p>左列像素按实际图集绘制掩码累计，右列是场景格网面积。活动物体可以在固定格网中没有记录。优先复用同族参数，其次补高度、粗糙度和透射。</p>
    ${table(["材质键","涉及访问","精灵掩码 px","场景格网 px","最大单次命中"],tiles)}</article>` :
      `<article><h2>瓦片均有 HRT 参数</h2>
      <p>本次路线上有 ${all.procedural.tile || 0} 套新瓦片、${all.procedural.decal || 0} 组贴花和
      ${all.procedural.backdrop || 0} 组远景使用程序材质，均待人工核验。</p>
      <div class="flex"><button data-show-tiles="1">查看新增瓦片</button>
      <a href="materials/${version}/index.json" download>下载材质索引 ↓</a></div></article>`}
    <article><h2>采集和渲染口径</h2>
    <p>关卡 ${num(all.updates)} 条记录与配对跑逐项一致。仅在对照跑重放原版升空抖动。TAS 游标 ${num(pin.cursor)}，实际输入步 ${num(pin.steps)}，差异来自 2A 的 SaveAndQuitReenter。每个访问都有实采动态样本，不是全帧成片。</p>
    <p>三层共提交 ${num(all.paths)} 个不同 Atlas 路径，${num(all.seenPaths)} 个在逐层掩码中命中。共 ${all.types} 类实体、${all.states} 种实体/动画组合；另有 ${registryStates.target} 类动态渲染目标，没有伪装成普通精灵。</p>
    <p>累计 ${num(all.intervals)} 个连续观测区间，其中 ${num(all.unsampled)} 个没有采到图像，已在「状态变化」中标记。按不同实体 / 动画组合计，有 ${all.sampledStates} 种至少采到一次。移除了 ${num(all.emptyStamps)} 个落到游戏层全透明像素的边缘标签。</p>
    ${all.riskSamples ? `<p>${all.riskSamples} 个暗部风险采样中，有 ${all.closedRisk} 个视口内的几何天空开口为零。仍可能有画外入射，需继续核对开口代理、灯光参数和特殊合成。</p>` : ""}
    <p>真实 VertexLight 的 ${all.vertex} 种载体中 ${all.lightRoles} 种使用新增材质族初值，${all.vertexFallback} 种暂用半径代理；
      ${all.bloomOnly} 类只有 Bloom，其中 ${all.bloomFixtures} 类仅借用定位。${all.skipped.solid || 0} 次光源采样被碰撞代理完整挡住，
      ${all.skipped.halo || 0} 次落在 64 px 外沿之外。${all.wetVisits} 次访问有水体入镜，${all.fluxSamples} 个样本有非零折射通量。</p>
    <p>暗部候选：剔除换房、过场、暂停、擦除、死亡与缩放。连续至少 3 个采样中，各有 ≥7,000 个原画和底图均可读的像素，≥55% 在 GI 里降到 6/255 以下，且全帧均值不到原画的一半。不等于已确认缺陷。</p>
    <p>原始素材仅留在本机。独立的背景层、贴花组、动态灯光问题与材质键是不同的工作项，不能按总数估算要生成的图片。</p></article>
    <div class="downloads">${Object.entries(urls).map(([file,name])=>`<a href="${file}" download>${name} ↓</a>`).join("")}</div>`;
}
function clearSelection() {
  selected = 0;
  $("inspection").textContent = "";
  draw();
}
function saveBefore() {
  if (!sample || page.chapter === "UI") return;
  const k = pageKey(page);
  if (notes[k]?.before && !confirm("替换本次访问已经留存的对照帧？")) return;
  annotation(k,{before:{version,digest:db.digest,id:page.id,frame:sample.frame,index:sample.index}});
  header(); detail(true); notice("已留存当前 GI 诊断帧的本地引用。");
}
function handleClick(e) {
  const el = e.target.closest("button");
  if (!el) return;
  const d = el.dataset;
  if ("tab" in d) selectTab(d.tab);
  else if ("ab" in d) {
    const p = pages.get(+d.ab);
    openPage(p.id, {index:p.prior.before ? p.prior.index : p.darkRanges[0].example, compare:true});
  }
  else if ("showTiles" in d) {
    $("matKind").value = "tile"; $("matStatus").value = "procedural";
    $("matSearch").value = ""; $("matArea").value = ""; selectTab("library");
  }
  else if ("page" in d) openPage(+d.page);
  else if ("chapter" in d) { filter = d.chapter; renderRooms(); }
  else if ("mode" in d) setLayout(d.mode);
  else if ("pane" in d) { pane = d.pane; detail(true); }
  else if ("step" in d) movePage(+d.step);
  else if ("sample" in d) jump(+d.sample);
  else if ("asset" in d) selectAsset(+d.asset);
  else if ("material" in d) selectMaterial(materials.get(+d.material).key);
  else if ("toggleMat" in d) {
    expandedMaterial = expandedMaterial === +d.toggleMat ? 0 : +d.toggleMat;
    drawLibrary();
  }
  else if ("materialPage" in d) openMaterialPage(+d.materialPage,+d.mid);
  else if ("related" in d) related(+d.related,+d.mat);
  else if ("pick" in d) {
    pause(); seek(page.visible[d.pick][3]).then(ok=> {if (ok) selectAsset(+d.pick);});
  } else if ("inspect" in d) inspectIssue(+d.inspect);
  else if ("jump" in d) openOccurrence(+d.jump,+d.hit);
  else if ("issue" in d) { activeIssue = activeIssue === +d.issue ? -1 : +d.issue; drawIssues(); }
  else if ("close" in d) {
    if (space === "issues") {activeIssue = -1; drawIssues();}
    else clearSelection();
  } else if ("state" in d) {
    const k = el.closest("[data-record]").dataset.record;
    annotation(k,{status:d.state});
    if (space === "issues") drawIssues();
    else { header(); detail(true); }
    renderRooms();
    if (el.isConnected) el.parentElement.querySelectorAll("button").forEach(b=>b.classList.toggle("active",b===el));
  } else if ("baseline" in d) saveBefore();
  else if ("compare" in d) previousGI();
  else if ("area" in d || "risks" in d) {
    filter = d.area || d.risks;
    $("roomFilter").value = d.risks ? "risk" : "";
    $("searchRoom").value = "";
    const p = filteredRooms()[0];
    if (p) openPage(p.id,{index:d.risks?p.darkRanges[0].example:undefined});
  }
}
function keyboard(e) {
  if (e.ctrlKey || e.altKey || e.metaKey || $("guide").open ||
      e.target.matches("input,textarea,select,[contenteditable]")) return;
  if (e.key === "?") {pause(); $("guide").showModal(); return;}
  if (space !== "room" || !sample) return;
  const commands = {
    " ":togglePlay, "ArrowLeft":()=>jump(current-1), "ArrowRight":()=>jump(current+1),
    "[":()=>movePage(-1), "]":()=>movePage(1), Escape:clearSelection,
    b:()=>{ if (db.summary.comparison && page.chapter !== "UI") {
      $("leftView").value = $("leftView").value === "control" ? "original" : "control";
      $("leftView").onchange();
    }},
    c:()=>setLayout({dual:"split",split:"single",single:"dual"}[layout]),
    z:()=>$("expand").click(), l:()=>$("toggleLight").click()
  };
  if (Object.hasOwn(commands,e.key)) { e.preventDefault(); commands[e.key](); }
}
function fromHash() {
  const params = new URLSearchParams(location.hash.slice(1));
  const id = params.has("v") ? Number(params.get("v")) : -1;
  const first = db.pages.find(p=>p.chapter==="1A") || db.pages[0];
  openPage(pages.has(id)?id:first.id, {
    compare:params.get("compare")==="1",
    index:params.has("i") && Number.isInteger(+params.get("i")) ? +params.get("i") : undefined,
    frame:params.has("f") ? +params.get("f") : undefined
  });
}
function bind() {
  document.addEventListener("click", handleClick);
  document.addEventListener("keydown", keyboard);
  document.addEventListener("visibilitychange",()=> {if (document.hidden) pause();});
  window.addEventListener("hashchange",fromHash);
  $("play").onclick = togglePlay;
  $("prior").onclick = ()=>jump(current-1);
  $("next").onclick = ()=>jump(current+1);
  $("seek").oninput = e=>jump(+e.target.value);
  $("frameJump").onchange = e=> {if (line) jump(nearest(+e.target.value));};
  $("frameJump").onkeydown = e=> {if(e.key==="Enter") e.target.blur();};
  $("toggleLight").onclick = e=> {
    showLights = !showLights;
    e.currentTarget.setAttribute("aria-pressed",showLights);draw();
  };
  $("expand").onclick = () => {
    const on = $("room").classList.toggle("expanded"); $("expand").textContent = on ? "还原" : "放大";
  };
  $("view").onchange = draw;
  $("leftView").onchange = ()=> {
    pause();
    if ($("leftView").value === "pinned") return previousGI();
    if (layout === "single") setLayout("dual");
    seek(current);
  };
  $("b").onpointermove = e => {
    if (layout === "split" && (e.buttons&1)) {
      const rect = $("b").getBoundingClientRect();
      split = Math.max(.01,Math.min(.99,(e.clientX-rect.left)/rect.width)); draw();
    }
    inspectPixel(e,false);
  };
  $("b").onpointerdown = e=> { if (layout === "split") e.target.setPointerCapture(e.pointerId); };
  $("b").onclick = e => {if (layout !== "split") inspectPixel(e,true);};
  $("b").onpointerleave = ()=> {if (sample) $("pixel").textContent = views[page.chapter==="UI"?"original":$("view").value][2];};
  $("searchRoom").oninput = $("roomFilter").onchange = ()=>renderRooms();
  document.addEventListener("input",e=>{
    if (e.target.id === "searchAsset") {assetQuery=e.target.value; assetRows();}
    if (e.target.id === "assetFilter") {assetFilter=e.target.value; assetRows();}
    if (["traceSearch","traceKind","onlyLogs"].includes(e.target.id)) stateRanges();
    if (e.target.matches(".note textarea")) annotation(e.target.closest("[data-record]").dataset.record,{text:e.target.value});
  });
  for (const k of ["priority","kind","area","reviewed","issueSearch"]) $(k).oninput = drawIssues;
  for (const k of ["matSearch","matKind","matStatus","matArea"]) $(k).oninput = drawLibrary;
  $("help").onclick = ()=> {pause(); $("guide").showModal();};
  $("import").onclick = ()=> $("jsonInput").click();
  $("jsonInput").onchange = e=> {restore(e.target.files[0]); e.target.value="";};
  $("export").onclick = backup;
}
function reviewCatalog(data) {
  db = data; version = data.version;
  noteKey = "CelesteRender.AnyReview." + db.pin.route;
  try { notes = JSON.parse(localStorage.getItem(noteKey) || "{}"); }
  catch { notice("此浏览器限制本地存储。请使用导入 / 导出保存批注。",true); }
  for (const a of db.registry.assets) assets.set(a.id,a);
  for (const m of Object.values(db.registry.materials)) materials.set(m.id,m);
  let interlude = 0;
  const byRoom = new Map();
  for (const p of db.pages) {
    pages.set(p.id,p);
    if (p.chapter !== "UI") {
      const room = p.chapter+"/"+p.room;
      if (!byRoom.has(room)) byRoom.set(room,[]);
      byRoom.get(room).push(p.id);
      repeat.set(p.id,byRoom.get(room));
    }
    const title = p.chapter === "UI" ? "幕间 "+pad(++interlude) : p.chapter+" / "+p.room+(p.occurrence>1?" ×"+p.occurrence:"");
    pageNames.set(p.id,title);
    const terms = [title,p.room,db.areas[p.chapter],...p.materialKeys,...Object.keys(p.objects),...Object.keys(p.states),
      ...Object.keys(p.flags),...Object.keys(p.bindings).map(k=>assetName(assets.get(+k)))];
    search.set(p.id,terms.join(" ").toLowerCase());
    for (const key of p.materialKeys) {
      if (!links.has(key)) links.set(key,[]);
      links.get(key).push(p.id);
    }
  }
  $("chapters").innerHTML = Object.keys({"":"全部",...db.areas}).map(k=>
    `<button data-chapter="${k}" title="${esc(db.areas[k]||"全部章节")}">${k||"全部"}</button>`).join("");
  $("view").innerHTML = Object.entries(views).map(([k,v])=>option(k,v[0])).join("");
  $("leftView").innerHTML = options({original:"原版画面",unlit:"未打光底图",gi:"Vulkan GI",pinned:"修复前留档"});
  if (db.summary.comparison) {
    $("leftView").insertAdjacentHTML("beforeend",option("control","基线 GI · B"));
    $("roomFilter").querySelector('[value="baseline"]').hidden = false;
  }
  $("kind").innerHTML = option("","全部类型") + options(db.kinds);
  $("area").innerHTML = option("","全部章节") + Object.keys(db.summary.areas).map(k=>option(k,k+" "+db.areas[k])).join("");
  $("matArea").innerHTML = $("area").innerHTML + option("UI","幕间");
  $("matKind").innerHTML = option("","全部类别") + options(families);
  $("matKind").value = "tile";
  $("matStatus").innerHTML = option("","全部状态") + options(db.registry.statuses);
  indexLibrary();
  progress(); setLayout("dual"); bind(); fromHash();
}

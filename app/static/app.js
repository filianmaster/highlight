(() => {
  "use strict";

  const app = document.getElementById("app");
  const $ = (sel, el = document) => el.querySelector(sel);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const STATUS = {
    queued: "В очереди", downloading: "Загрузка", preparing: "Подготовка", transcribing: "Расшифровка",
    analyzing: "Поиск моментов", ready: "Готово", error: "Ошибка",
  };

  // ---------------------------------------------------------------- утилиты

  function fmt(t) {
    t = Math.max(0, Math.floor(t));
    const h = Math.floor(t / 3600), m = Math.floor((t % 3600) / 60), s = t % 60;
    const ss = String(s).padStart(2, "0");
    return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
  }
  const fmtP = (t) => `${fmt(t)}.${Math.floor((Math.max(0, t) % 1) * 10)}`;

  async function api(path, opts) {
    const r = await fetch("/api" + path, opts);
    if (!r.ok) {
      let msg = "Ошибка запроса";
      try { const j = await r.json(); msg = typeof j.detail === "string" ? j.detail : msg; } catch { /* не json */ }
      throw new Error(msg);
    }
    return r.json();
  }

  let toastTimer = null;
  function toast(text) {
    const el = $("#toast");
    el.textContent = text;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove("show"), 2400);
  }

  function copy(text) {
    const done = () => toast("Скопировано");
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(done, () => toast("Не удалось скопировать"));
    else toast("Копирование недоступно в этом браузере");
  }

  // Цвет «жара»: от спокойного фиолетового к коралловому и янтарному
  const STOPS = [[0, [75, 62, 130]], [0.35, [124, 108, 255]], [0.7, [255, 93, 122]], [1, [255, 184, 77]]];
  function ramp(v) {
    v = Math.min(1, Math.max(0, v));
    for (let i = 1; i < STOPS.length; i++) {
      if (v <= STOPS[i][0]) {
        const [a, ca] = STOPS[i - 1], [b, cb] = STOPS[i];
        const t = (v - a) / (b - a);
        return `rgb(${ca.map((x, k) => Math.round(x + (cb[k] - x) * t)).join(",")})`;
      }
    }
    return "rgb(255,184,77)";
  }

  // ---------------------------------------------------------------- маршрутизация

  let pollTimer = null, exportTimer = null, routeToken = 0, onLeave = null;

  function route() {
    routeToken++;
    clearTimeout(pollTimer);
    clearTimeout(exportTimer);
    if (onLeave) { onLeave(); onLeave = null; }
    const m = location.hash.match(/^#\/p\/([a-f0-9]{12})$/);
    if (m) showProject(m[1]); else showHome();
  }
  window.addEventListener("hashchange", route);

  // ---------------------------------------------------------------- главная

  async function showHome() {
    const token = routeToken;
    let cfg = { ai: false };
    try { cfg = await api("/config"); } catch { /* сервер без конфига: идём дальше */ }
    if (token !== routeToken) return;

    app.innerHTML = `
      <section class="intro">
        <div>
          <h1>Найдём смешные моменты в записи стрима</h1>
          <p>Загрузи запись или вставь ссылку. Хайлайт расшифрует речь, отметит лучшие моменты на карте стрима и поможет собрать из них вертикальные ролики для YouTube Shorts.</p>
          <p class="note ${cfg.ai ? "ok" : ""}">${cfg.ai
            ? "Умный поиск включён: моменты выбирает Claude."
            : "Умный поиск выключен: моменты ищутся по громкости и словам. Чтобы включить Claude, добавь ключ ANTHROPIC_API_KEY (см. README)."}</p>
        </div>
        <div class="intake">
          <label class="drop" id="drop" tabindex="0">
            <input type="file" id="file" accept="video/*,.mkv,.ts,.flv" hidden>
            <strong>Перетащи запись сюда</strong>
            <span>или нажми, чтобы выбрать файл</span>
          </label>
          <form class="urlform" id="urlform">
            <input type="url" id="url" placeholder="Ссылка на запись (Twitch, YouTube…)" required aria-label="Ссылка на запись">
            <button class="btn primary">Загрузить</button>
          </form>
          <div class="up" id="up" hidden><div class="bar"><i id="upbar"></i></div><span id="uptext"></span></div>
          <p class="err" id="err" role="alert"></p>
        </div>
      </section>
      <section class="projects"><h2>Проекты</h2><ul id="plist"></ul></section>`;

    const drop = $("#drop"), file = $("#file");
    drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); file.click(); } });
    ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
    ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
    drop.addEventListener("drop", (e) => { if (e.dataTransfer.files[0]) startUpload(e.dataTransfer.files[0]); });
    file.addEventListener("change", () => { if (file.files[0]) startUpload(file.files[0]); });

    $("#urlform").addEventListener("submit", async (e) => {
      e.preventDefault();
      $("#err").textContent = "";
      try {
        const p = await api("/projects/url", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ url: $("#url").value }) });
        location.hash = "#/p/" + p.id;
      } catch (err) { $("#err").textContent = err.message; }
    });

    const refresh = async () => {
      let list = [];
      try { list = await api("/projects"); } catch { return; }
      if (token !== routeToken) return;
      renderProjectList(list);
      if (list.some((p) => p.status !== "ready" && p.status !== "error")) pollTimer = setTimeout(refresh, 3000);
    };
    refresh();
  }

  function renderProjectList(list) {
    const ul = $("#plist");
    if (!ul) return;
    if (!list.length) { ul.innerHTML = `<li class="empty">Пока пусто. Загрузи первую запись выше.</li>`; return; }
    ul.innerHTML = list.map((p) => {
      const date = new Date(p.created * 1000).toLocaleString("ru-RU", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });
      const meta = p.status === "ready" ? `${p.moments_count} моментов, ${date}` : date;
      return `<li>
        <a href="#/p/${p.id}"><span class="pt">${esc(p.title)}</span><span class="ps ${p.status}">${STATUS[p.status] || p.status}</span><span class="pm">${meta}</span></a>
        <button class="x" data-del="${p.id}" aria-label="Удалить проект ${esc(p.title)}">×</button>
      </li>`;
    }).join("");
    ul.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", async () => {
      if (!confirm("Удалить проект вместе с видео и готовыми шортсами?")) return;
      try { await api("/projects/" + b.dataset.del, { method: "DELETE" }); } catch (e) { toast(e.message); }
      route();
    }));
  }

  function startUpload(f) {
    const up = $("#up"), bar = $("#upbar"), text = $("#uptext");
    $("#err").textContent = "";
    up.hidden = false;
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/projects/upload?filename=" + encodeURIComponent(f.name));
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      bar.style.width = (e.loaded / e.total) * 100 + "%";
      text.textContent = `Загружаю ${f.name}: ${Math.round((e.loaded / e.total) * 100)}%`;
    };
    xhr.onload = () => {
      let j = {};
      try { j = JSON.parse(xhr.responseText); } catch { /* пустой ответ */ }
      if (xhr.status < 300 && j.id) { location.hash = "#/p/" + j.id; return; }
      up.hidden = true;
      $("#err").textContent = j.detail || "Не удалось загрузить файл";
    };
    xhr.onerror = () => { up.hidden = true; $("#err").textContent = "Нет связи с сервером"; };
    xhr.send(f);
  }

  // ---------------------------------------------------------------- проект

  async function showProject(pid) {
    const token = routeToken;
    let p;
    try { p = await api("/projects/" + pid); } catch {
      if (token !== routeToken) return;
      app.innerHTML = `<p class="empty">Проект не найден. <a href="#/">К проектам</a></p>`;
      return;
    }
    if (token !== routeToken) return;
    if (p.status === "error") return renderFailed(p);
    if (p.status !== "ready") {
      renderProgress(p);
      pollTimer = setTimeout(() => showProject(pid), 1500);
      return;
    }
    renderStudio(p);
  }

  function renderFailed(p) {
    app.innerHTML = `<section class="working">
      <h1>Не получилось обработать запись</h1>
      <p class="err">${esc(p.error || "Неизвестная ошибка")}</p>
      <p><a class="btn" href="#/">К проектам</a></p></section>`;
  }

  function renderProgress(p) {
    const order = ["downloading", "preparing", "transcribing", "analyzing"];
    const labels = { downloading: "Скачиваю запись", preparing: "Готовлю звук", transcribing: "Расшифровываю речь", analyzing: "Ищу смешные моменты" };
    const steps = p.origin === "url" ? order : order.slice(1);
    const cur = Math.max(steps.indexOf(p.status), 0);
    const pct = Math.round((p.progress || 0) * 100);
    app.innerHTML = `<section class="working">
      <h1>${esc(p.title)}</h1>
      <ol class="steps">${steps.map((s, i) => `<li class="${i < cur ? "done" : i === cur ? "active" : ""}">${labels[s]}</li>`).join("")}</ol>
      <div class="bar"><i style="width:${pct}%"></i></div>
      <p class="meta">${esc(p.stage_label || "")}, ${pct}%</p>
      <p class="meta">Длинные записи обрабатываются дольше самого видео. Страницу можно закрыть: обработка продолжится на сервере, а проект появится в списке.</p>
      <p><a class="btn" href="#/">К проектам</a></p>
    </section>`;
  }

  // ---------------------------------------------------------------- студия

  const S = { p: null, moments: [], sel: null, playEnd: null, sort: "rank", seq: 0, opts: { mode: "blur", crop_x: 0.5, subtitles: true }, max: 180 };

  async function renderStudio(p) {
    const token = routeToken;
    S.p = p;
    S.moments = p.moments.map((m) => ({ ...m }));
    S.sel = null; S.playEnd = null; S.sort = "rank";
    try { S.max = (await api("/config")).max_short_seconds || 180; } catch { /* оставляем 180 */ }
    if (token !== routeToken) return;

    const note = p.analysis && p.analysis.note ? `<p class="banner">${esc(p.analysis.note)}</p>` : "";
    app.innerHTML = `
      <div class="studio-head">
        <a class="btn small" href="#/">Проекты</a>
        <h1>${esc(p.title)}</h1>
        <button class="btn small" id="del">Удалить</button>
      </div>
      <div class="studio">
        <div>
          <div class="player"><video id="vid" src="/api/projects/${p.id}/video" controls playsinline preload="metadata"></video></div>
          <div class="timeline-wrap">
            <div class="timeline" id="tl" aria-label="Карта интереса по записи: чем ярче, тем вероятнее смешной момент">
              <canvas id="heat"></canvas><div class="sel" id="tlsel" hidden></div><div class="head" id="tlhead"></div><div id="tlmarks"></div>
            </div>
            <div class="timeline-hint"><span>0:00</span><span>${fmt(p.duration)}</span></div>
            <p class="timeline-tip">Чем ярче столбик, тем вероятнее смешной момент. Кликни по карте, чтобы перемотать.</p>
          </div>
          <div id="editor"></div>
          <section class="exports"><h2>Готовые шортсы</h2><ul id="exlist"></ul></section>
        </div>
        <aside class="moments">
          <div class="moments-head"><h2>Моменты<small id="mcount"></small></h2><button class="btn small" id="own">Свой фрагмент</button></div>
          ${note}
          <div class="tools"><button class="btn small on" data-sort="rank">По рейтингу</button><button class="btn small" data-sort="time">По времени</button></div>
          <ol id="mlist"></ol>
        </aside>
      </div>`;

    const vid = $("#vid");
    onLeave = () => { vid.pause(); };

    $("#del").addEventListener("click", async () => {
      if (!confirm("Удалить проект вместе с видео и готовыми шортсами?")) return;
      try { await api("/projects/" + p.id, { method: "DELETE" }); location.hash = "#/"; } catch (e) { toast(e.message); }
    });

    vid.addEventListener("timeupdate", () => {
      $("#tlhead").style.left = (vid.currentTime / p.duration) * 100 + "%";
      if (S.playEnd !== null && vid.currentTime >= S.playEnd) { vid.pause(); S.playEnd = null; }
    });

    $("#tl").addEventListener("click", (e) => {
      if (e.target.closest(".mark")) return;
      const r = $("#tl").getBoundingClientRect();
      S.playEnd = null;
      vid.currentTime = Math.min(Math.max((e.clientX - r.left) / r.width, 0), 1) * p.duration;
    });
    $("#tlmarks").addEventListener("click", (e) => { const b = e.target.closest(".mark"); if (b) selectMoment(b.dataset.id, true); });
    $("#mlist").addEventListener("click", (e) => { const b = e.target.closest("[data-id]"); if (b) selectMoment(b.dataset.id, true); });

    document.querySelectorAll(".tools [data-sort]").forEach((b) => b.addEventListener("click", () => {
      S.sort = b.dataset.sort;
      document.querySelectorAll(".tools [data-sort]").forEach((x) => x.classList.toggle("on", x === b));
      renderList();
    }));

    $("#own").addEventListener("click", () => {
      const t = vid.currentTime, id = "c" + ++S.seq;
      S.moments.unshift({ id, start: t, end: Math.min(p.duration, t + 30), score: null, title: "Мой фрагмент", description: "#shorts", reason: "Выбрано вручную", custom: true });
      selectMoment(id, false);
    });

    const onResize = () => drawHeat();
    window.addEventListener("resize", onResize);
    const prevLeave = onLeave;
    onLeave = () => { prevLeave(); window.removeEventListener("resize", onResize); };

    drawHeat();
    renderList();
    renderEditor();
    renderTimeline();
    renderExports();
    pollExports();
    if (S.moments.length) selectMoment(S.moments[0].id, false);
  }

  function drawHeat() {
    const c = $("#heat");
    if (!c) return;
    const dpr = window.devicePixelRatio || 1;
    const w = c.clientWidth, h = c.clientHeight;
    c.width = w * dpr; c.height = h * dpr;
    const ctx = c.getContext("2d");
    ctx.scale(dpr, dpr);
    const heat = S.p.heat || [];
    if (!heat.length) return;
    const bw = w / heat.length;
    heat.forEach((v, i) => {
      const bh = Math.max(3, v * (h - 8));
      ctx.fillStyle = ramp(v);
      ctx.fillRect(i * bw, h - bh, Math.ceil(bw) + 0.5, bh);
    });
  }

  function renderTimeline() {
    const dur = S.p.duration;
    $("#tlmarks").innerHTML = S.moments.map((m) =>
      `<button class="mark ${S.sel && S.sel.id === m.id ? "on" : ""}" data-id="${m.id}" aria-label="Момент: ${esc(m.title)}" style="left:${(m.start / dur) * 100}%;width:${Math.max(((m.end - m.start) / dur) * 100, 0.6)}%"></button>`
    ).join("");
    const sel = $("#tlsel");
    if (S.sel) {
      sel.hidden = false;
      sel.style.left = (S.sel.start / dur) * 100 + "%";
      sel.style.width = Math.max(((S.sel.end - S.sel.start) / dur) * 100, 0.3) + "%";
    } else sel.hidden = true;
  }

  function renderList() {
    $("#mcount").textContent = S.moments.length ? S.moments.length : "";
    const items = S.sort === "time" ? [...S.moments].sort((a, b) => a.start - b.start) : S.moments;
    $("#mlist").innerHTML = items.length ? items.map((m) => `
      <li><button class="m" data-id="${m.id}" aria-current="${Boolean(S.sel && S.sel.id === m.id)}">
        ${m.score === null ? `<span class="score own">свой</span>` : `<span class="score" style="background:${ramp(m.score)}">${Math.round(m.score * 100)}</span>`}
        <span class="m-main"><b>${esc(m.title)}</b><span class="m-time">${fmt(m.start)} – ${fmt(m.end)} (${Math.round(m.end - m.start)} с)</span><span class="m-why">${esc(m.reason)}</span></span>
      </button></li>`).join("")
      : `<li class="empty">Подходящих моментов не нашлось. Нажми «Свой фрагмент» и выбери отрезок сам.</li>`;
  }

  function playRange(a, b) {
    const vid = $("#vid");
    vid.currentTime = a;
    S.playEnd = b;
    vid.play().catch(() => { /* браузер мог запретить автозапуск */ });
  }

  function selectMoment(id, play) {
    S.sel = S.moments.find((m) => m.id === id) || null;
    renderList(); renderEditor(); renderTimeline();
    if (S.sel) {
      if (play) playRange(S.sel.start, S.sel.end);
      else $("#vid").currentTime = S.sel.start;
    }
  }

  function renderEditor() {
    const box = $("#editor");
    const m = S.sel;
    if (!m) { box.innerHTML = ""; return; }
    const o = S.opts;
    box.innerHTML = `<div class="editor">
      <h2>Шортс из выбранного момента</h2>
      <p class="why">${esc(m.reason)}</p>
      <div class="range">
        ${["start", "end"].map((k) => `<div class="rg"><b>${k === "start" ? "Начало" : "Конец"}</b><output id="o-${k}"></output>
          <div class="row"><button type="button" class="btn small" data-k="${k}" data-d="-1">−1 с</button><button type="button" class="btn small" data-k="${k}" data-d="1">+1 с</button>
          <button type="button" class="btn small" data-now="${k}">Из плеера</button></div></div>`).join("")}
      </div>
      <p class="len" id="len"></p>
      <button type="button" class="btn small" id="preview" style="justify-self:start">Посмотреть фрагмент</button>
      <label class="field"><span>Название <button type="button" class="btn link" data-copy="title">Копировать</button></span><input type="text" id="f-title" maxlength="120" value="${esc(m.title)}"></label>
      <label class="field"><span>Описание <button type="button" class="btn link" data-copy="description">Копировать</button></span><textarea id="f-desc" rows="3">${esc(m.description)}</textarea></label>
      <fieldset class="fmt"><legend>Как уместить кадр в вертикаль</legend>
        <label><input type="radio" name="mode" value="blur" ${o.mode === "blur" ? "checked" : ""}>Целиком на размытом фоне<small>Видно весь экран</small></label>
        <label><input type="radio" name="mode" value="crop" ${o.mode === "crop" ? "checked" : ""}>Обрезать до вертикали<small>Крупнее, но часть кадра уходит</small></label>
      </fieldset>
      <label class="shift" id="shift" ${o.mode === "crop" ? "" : "hidden"}>Сдвиг кадра по горизонтали: слева направо<input type="range" id="f-x" min="0" max="1" step="0.01" value="${o.crop_x}"></label>
      <label class="check"><input type="checkbox" id="f-subs" ${o.subtitles ? "checked" : ""}>Добавить субтитры</label>
      <button type="button" class="btn primary" id="make">Сделать шортс</button>
    </div>`;

    const refresh = () => {
      $("#o-start").textContent = fmtP(m.start);
      $("#o-end").textContent = fmtP(m.end);
      const len = m.end - m.start, bad = len > S.max || len < 1;
      $("#len").textContent = len > S.max ? `Длина ${Math.round(len)} с: шортс не может быть длиннее ${S.max} с` : `Длина ${len.toFixed(1)} с`;
      $("#len").classList.toggle("bad", bad);
      $("#make").disabled = bad;
      renderTimeline();
    };
    const setBound = (k, v) => {
      if (k === "start") m.start = Math.min(Math.max(0, v), m.end - 1);
      else m.end = Math.max(Math.min(S.p.duration, v), m.start + 1);
      refresh();
    };
    refresh();

    box.querySelectorAll("[data-d]").forEach((b) => b.addEventListener("click", () => setBound(b.dataset.k, m[b.dataset.k] + Number(b.dataset.d))));
    box.querySelectorAll("[data-now]").forEach((b) => b.addEventListener("click", () => setBound(b.dataset.now, $("#vid").currentTime)));
    $("#preview").addEventListener("click", () => playRange(m.start, m.end));
    $("#f-title").addEventListener("input", (e) => { m.title = e.target.value; });
    $("#f-desc").addEventListener("input", (e) => { m.description = e.target.value; });
    $("#f-title").addEventListener("change", renderList);
    box.querySelectorAll("[data-copy]").forEach((b) => b.addEventListener("click", () => copy(m[b.dataset.copy])));
    box.querySelectorAll('input[name="mode"]').forEach((r) => r.addEventListener("change", () => {
      o.mode = r.value; $("#shift").hidden = o.mode !== "crop";
    }));
    $("#f-x").addEventListener("input", (e) => { o.crop_x = Number(e.target.value); });
    $("#f-subs").addEventListener("change", (e) => { o.subtitles = e.target.checked; });
    $("#make").addEventListener("click", makeShort);
  }

  // ---------------------------------------------------------------- шортсы

  async function makeShort() {
    const m = S.sel, btn = $("#make");
    btn.disabled = true;
    try {
      const e = await api(`/projects/${S.p.id}/exports`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ start: m.start, end: m.end, mode: S.opts.mode, crop_x: S.opts.crop_x, subtitles: S.opts.subtitles, title: m.title }),
      });
      S.p.exports.unshift(e);
      renderExports();
      pollExports();
      toast("Собираю шортс…");
    } catch (err) { toast(err.message); }
    btn.disabled = false;
  }

  function pollExports() {
    clearTimeout(exportTimer);
    if (!S.p.exports.some((e) => e.status === "rendering")) return;
    exportTimer = setTimeout(async () => {
      try {
        const p = await api("/projects/" + S.p.id);
        const finished = S.p.exports.filter((e) => e.status === "rendering").length - p.exports.filter((e) => e.status === "rendering").length;
        S.p.exports = p.exports;
        renderExports();
        if (finished > 0) toast("Шортс готов");
      } catch { /* повторим на следующем тике */ }
      pollExports();
    }, 1200);
  }

  function renderExports() {
    const ul = $("#exlist");
    if (!ul) return;
    const list = S.p.exports;
    if (!list.length) { ul.innerHTML = `<li class="empty">Здесь появятся собранные шортсы. Выбери момент и нажми «Сделать шортс».</li>`; return; }
    ul.querySelectorAll(".empty").forEach((el) => el.remove());
    // обновляем только то, что изменилось, чтобы не сбрасывать воспроизведение готовых роликов
    [...list].reverse().forEach((e) => {
      let li = ul.querySelector(`[data-eid="${e.id}"]`);
      if (!li) { li = document.createElement("li"); li.className = "xi"; li.dataset.eid = e.id; ul.prepend(li); }
      if (li.dataset.state !== e.status) {
        li.dataset.state = e.status;
        const meta = `${fmt(e.start)} – ${fmt(e.end)} в записи`;
        if (e.status === "done") {
          const url = `/api/projects/${S.p.id}/exports/${e.file}`;
          const fname = (e.title || "short").replace(/[\\/:*?"<>|]+/g, " ").trim().slice(0, 80) || "short";
          li.innerHTML = `<video src="${url}" controls playsinline preload="metadata"></video>
            <div class="xt"><b>${esc(e.title)}</b><span class="muted">${meta}</span>
            <a class="btn primary" href="${url}" download="${esc(fname)}.mp4">Скачать MP4</a></div>`;
        } else if (e.status === "error") {
          li.innerHTML = `<div class="xt"><b>${esc(e.title)}</b><p class="err">${esc(e.error || "Не удалось собрать шортс")}</p></div>`;
        } else {
          li.innerHTML = `<div class="xt"><b>${esc(e.title)}</b><span class="muted">${meta}</span><div class="bar"><i></i></div><span class="muted" data-pct></span></div>`;
        }
      }
      if (e.status === "rendering") {
        const pct = Math.round((e.progress || 0) * 100);
        li.querySelector(".bar > i").style.width = pct + "%";
        li.querySelector("[data-pct]").textContent = `Собираю шортс, ${pct}%`;
      }
    });
  }

  route();
})();

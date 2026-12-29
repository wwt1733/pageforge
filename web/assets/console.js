const $ = (id) => document.getElementById(id);
const esc = (x) =>
    String(x ?? "").replace(
        /[&<>"']/g,
        (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
    );
const tm = (ms) => (ms > 0 ? new Date(ms).toLocaleTimeString("zh-CN", { hour12: false }) : "—");
const clock = (ms) => (ms > 0 ? new Date(ms).toLocaleString("zh-CN", { hour12: false }) : "—");
const warn = (msg) => {
    $("error").textContent = msg || "";
    $("error").hidden = !msg;
};
let apiKey = "";
async function api(path, data, method, allowed = []) {
    const headers = { "X-API-Key": apiKey || "local" };
    const opts = {
        headers,
        method: method || (data !== undefined ? "POST" : "GET"),
        cache: "no-store",
        signal: AbortSignal.timeout(60000),
    };
    if (data instanceof FormData) opts.body = data;
    else if (data !== undefined) {
        headers["Content-Type"] = "application/json";
        opts.body = JSON.stringify(data);
    }
    const r = await fetch("/api/" + path, opts);
    if (r.status === 401 || r.status === 403) {
        if (!$("auth").open) $("auth").showModal();
        throw Error("请使用有权限的访问密钥");
    }
    if (allowed.includes(r.status)) return null;
    const text = await r.text();
    let body = null;
    try {
        body = JSON.parse(text);
    } catch {
        body = text;
    }
    if (!r.ok)
        throw Error(
            (body?.error || (typeof body?.detail === "string" ? body.detail : "请求失败")) +
                " (" +
                r.status +
                ")",
        );
    return body;
}
function action(fn) {
    return async (ev) => {
        const button = ev?.currentTarget;
        if (button?.tagName === "BUTTON") button.disabled = true;
        warn("");
        try {
            await fn(ev);
        } catch (e) {
            warn(e.message);
        } finally {
            if (button?.tagName === "BUTTON") button.disabled = false;
        }
    };
}
function authentication(fn) {
    $("login").onclick = () => {
        $("secret").value = apiKey;
        $("auth").showModal();
    };
    $("access").onsubmit = action(async (e) => {
        e.preventDefault();
        apiKey = $("secret").value.trim();
        $("secret").value = "";
        $("auth").close();
        await fn();
    });
    $("cancel").onclick = () => $("auth").close();
}

const phases = {
    queued: ["排队中", "warn"],
    running: ["解析中", ""],
    done: ["已完成", ""],
    failed: ["失败", "fail"],
    cancelled: ["已取消", "idle"],
};
const reasons = {
    accepted: "文件已接收",
    claimed: "解析进程领取任务",
    published: "结果已发布",
    user_cancelled: "手动取消",
    manual_retry: "重新排队",
    lease_expired: "工作节点失联，回收任务",
    conversion_timeout: "解析超过时限",
    format_mismatch: "文件内容和扩展名不符",
    cannot_parse: "文件无法解析",
    ocr_dependency_missing: "当前节点没有安装 OCR",
    process_exited: "解析进程异常退出",
    input_unavailable: "读取原件失败",
    shutdown: "工作节点关闭",
    invalid_encoding: "请转换为 UTF-8 文本",
};
const ongoing = (j) => ["running", "queued"].includes(j.phase);
const badge = (p) =>
    '<span class="pill ' + phases[p][1] + '"><i class="light"></i>' + phases[p][0] + "</span>";
const size = (n) => (n < 1024 ? n + " B" : (n / 1024).toFixed(1) + " KB");
const msg = (e) => reasons[e] || e;
let jobs = [],
    active = null,
    tab = "result",
    page = 1,
    loaded = "",
    counter = 0,
    pending = 0,
    generation = 0;
const allowed = (j) =>
    ({
        all: true,
        other: ["failed", "cancelled"].includes(j.phase),
        done: j.phase === "done",
        active: ongoing(j),
    })[$("filter").value];
function listing() {
    const html =
        jobs
            .filter(allowed)
            .map(
                (j) =>
                    '<button aria-pressed="' +
                    (j.id === active?.id) +
                    '" data-job="' +
                    j.id +
                    '" class="job"><span class="type ' +
                    esc(j.file_kind) +
                    '">' +
                    esc(j.file_kind.toUpperCase()) +
                    "</span><span><strong>" +
                    esc(j.filename) +
                    "</strong><small>" +
                    tm(j.created_ms) +
                    " · " +
                    size(j.size_bytes) +
                    (j.unit_count ? " · " + j.written + "/" + j.unit_count + " 页" : "") +
                    "</small></span>" +
                    badge(j.phase) +
                    "</button>",
            )
            .join("") || '<p class="empty">当前列表没有任务</p>';
    if ($("queue").dataset.signature !== html) {
        $("queue").innerHTML = html;
        $("queue").dataset.signature = html;
    }
}
function stats(c) {
    const s = c.counts,
        w = c.workers;
    $("stats").innerHTML =
        '<div class="kpi"><div><span>可用队列容量</span><progress aria-label="剩余容量" max="' +
        c.capacity +
        '" value="' +
        c.free +
        '"></progress></div><strong>' +
        c.free +
        "<span> / " +
        c.capacity +
        "</span></strong></div>" +
        [
            ["等待处理", s.queued],
            ["解析中", s.running],
            ["已完成", s.done],
            ["处理失败", s.failed],
        ]
            .map(([k, n]) => '<div class="kpi"><span>' + k + "</span><strong>" + (n || 0) + "</strong></div>")
            .join("");
    $("live").classList.toggle("off", !w.slots);
    $("live").lastElementChild.textContent = w.slots ? w.slots + " 个处理槽在线" : "等待处理节点";
    $("ocr").disabled = !c.ocr;
    if (!c.ocr) $("ocr").checked = false;
    $("ocrHint").textContent = c.ocr ? "无文字时自动识别" : "未启用 OCR 组件";
    $("limit").textContent =
        "PDF · Office · TXT" + (c.ocr ? " · 图片" : "") + "　≤ " + c.max_bytes / 1048576 + " MB";
    $("files").accept = c.formats
        .filter((x) => c.ocr || !["jpg", "jpeg", "png"].includes(x))
        .map((f) => "." + f)
        .join(",");
}
async function inspect() {
    const ticket = ++counter,
        j = active;
    if (!j) return;
    const complete = j.phase === "done",
        progress = ongoing(j);
    $("filename").textContent = j.filename;
    $("phase").innerHTML = badge(j.phase);
    $("meta").textContent =
        "#" +
        j.id.slice(0, 10) +
        " · " +
        size(j.size_bytes) +
        " · " +
        clock(j.created_ms) +
        (j.ocr ? " · OCR" : "");
    $("halt").hidden = !progress;
    $("retry").hidden = progress || complete;
    $("download").hidden = !complete;
    $("pager").hidden = tab !== "result" || !complete;
    $("prev").disabled = page <= 1;
    $("next").disabled = page >= j.unit_count;
    $("ordinal").textContent = page + " / " + j.unit_count;
    for (const t of ["log", "result"]) $(t).setAttribute("aria-pressed", tab === t);
    const state = [j.id, j.updated_ms, j.attempt, j.written, j.phase, page, tab].join("/");
    if (loaded === state) return;
    let body;
    if (tab === "log") {
        const rows = await api("jobs/" + j.id + "/history");
        body =
            '<div class="sheet">' +
            rows
                .map(
                    (r) =>
                        '<div class="entry"><time class="mono small">' +
                        clock(r.at_ms) +
                        "</time><div>" +
                        badge(r.phase) +
                        "</div><span>" +
                        esc(msg(r.reason)) +
                        "</span></div>",
                )
                .join("") +
            "</div>";
    } else if (complete) {
        const [p] = await api("jobs/" + j.id + "/pages?after=" + (page - 1) + "&limit=1");
        body =
            '<article class="sheet"><div class="between"><h3>' +
            esc(p.title) +
            '</h3><span class="kicker">' +
            esc(p.method) +
            "</span></div><pre>" +
            esc(p.body || "本页没有可提取的文字") +
            "</pre></article>";
    } else {
        body =
            '<div class="welcome empty"><h2>' +
            phases[j.phase][0] +
            "</h2>" +
            (progress
                ? '<progress aria-label="转换进度" ' +
                  (j.unit_count ? 'value="' + j.written + '" max="' + j.unit_count + '"' : "") +
                  "></progress><p>" +
                  (j.unit_count
                      ? "已写入 " + j.written + " / " + j.unit_count + " 页"
                      : "完成后会自动展示结果") +
                  "</p>"
                : "") +
            "<p>" +
            esc(msg(j.error_code)) +
            "</p></div>";
    }
    if (ticket !== counter) return;
    $("canvas").innerHTML = body;
    $("canvas").scrollTop = 0;
    loaded = state;
}
async function refresh() {
    const token = ++pending;
    const [c, rows] = await Promise.all([api("capacity"), api("jobs")]);
    if (token !== pending) return;
    stats(c);
    jobs = rows;
    if (active && !rows.some((j) => j.id === active.id)) {
        const item = await api("jobs/" + active.id);
        if (token !== pending) return;
        active = item;
    } else active = jobs.find((j) => j.id === active?.id) || jobs[0];
    listing();
    await inspect();
}
async function choose(j) {
    active = j;
    page = 1;
    tab = "result";
    loaded = "";
    listing();
    await inspect();
}
$("queue").onclick = action(async (ev) => {
    const id = ev.target.closest("[data-job]")?.dataset.job;
    if (!id) return;
    await choose(jobs.find((j) => j.id === id));
    if (innerWidth <= 840) document.querySelector(".inspect").scrollIntoView({ behavior: "smooth" });
});
$("filter").onchange = listing;
for (const t of ["result", "log"])
    $(t).onclick = action(async () => {
        tab = t;
        await inspect();
    });
for (const [b, delta] of [
    ["prev", -1],
    ["next", 1],
])
    $(b).onclick = async () => {
        page = Math.max(1, Math.min(active.unit_count, page + delta));
        try {
            await inspect();
        } catch (e) {
            warn(e.message);
        }
    };
for (const [b, path] of [
    ["halt", "cancel"],
    ["retry", "retry"],
])
    $(b).onclick = action(async () => {
        const job = await api("jobs/" + active.id + "/" + path, {});
        await choose(job);
        await refresh();
    });
$("download").onclick = action(async () => {
    const j = active;
    const text = await api("jobs/" + j.id + "/markdown");
    const url = URL.createObjectURL(new Blob([text], { type: "text/markdown;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = j.filename.replace(/\.[^.]+$/, "") + ".md";
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 2000);
});
async function send(files) {
    const errs = [],
        epoch = generation;
    let last;
    for (const f of files) {
        if (generation !== epoch) return;
        const data = new FormData();
        data.set("file", f);
        data.set("ocr", String($("ocr").checked || /\.(png|jpg|jpeg)$/i.test(f.name)));
        try {
            last = (await api("jobs", data)).job;
        } catch (err) {
            errs.push(f.name + " · " + err.message);
        }
    }
    if (generation !== epoch) return;
    $("filter").value = "all";
    if (last) await choose(last);
    await refresh();
    if (errs.length) warn(errs.join("\n"));
}
$("drop").onclick = () => $("files").click();
$("files").onchange = action(async () => {
    const batch = [...$("files").files];
    $("files").value = "";
    await send(batch);
});
$("drop").ondragover = (ev) => {
    ev.preventDefault();
    $("drop").classList.add("hover");
};
$("drop").ondragleave = () => $("drop").classList.remove("hover");
$("drop").ondrop = action(async (ev) => {
    ev.preventDefault();
    $("drop").classList.remove("hover");
    await send([...ev.dataTransfer.files]);
});
$("example").onclick = action(() =>
    send([
        new File(
            [
                "仓储交接记录　/　演示文档\n\n站点　青禾周转中心　　　　　班次　早班\n批次　WH-0827-A　　　　　　记录类型　到货复核\n\n01　到货与验收\n首批 48 箱已完成入库扫描。复核发现两箱外包装挤压，移至 B-07 待检区，余下 46 箱进入上架流程。\n\n02　待办事项\n请下一班复核破损照片和签收单，补充异常件处理结果。\f复核清单\n\n□ 关联签收单和批次号\n□ 确认 B-07 待检区的两件库存状态\n□ 复核处理结果并归档\f附录　字段解释\n\nWH　入库批次\nB-07　异常件货位\n\n本文件全部内容均为合成样例。",
            ],
            "到货交接与异常复核.txt",
            { type: "text/plain" },
        ),
    ]),
);
$("refresh").onclick = action(refresh);
const empty = $("canvas").innerHTML;
authentication(async () => {
    generation++;
    counter++;
    pending++;
    jobs = [];
    active = null;
    loaded = "";
    listing();
    $("stats").replaceChildren();
    $("filename").textContent = "选择一份文档";
    for (const id of ["phase", "meta"]) $(id).replaceChildren();
    for (const id of ["pager", "halt", "retry", "download"]) $(id).hidden = true;
    $("canvas").innerHTML = empty;
    page = 1;
    tab = "result";
    await refresh();
});
async function loop() {
    if (!document.hidden && !$("auth").open) {
        try {
            await refresh();
        } catch (e) {
            warn(e.message);
            $("live").lastElementChild.textContent = "连接中断";
            $("live").classList.add("off");
        }
    }
    setTimeout(loop, jobs.some(ongoing) ? 950 : 5500);
}
loop();

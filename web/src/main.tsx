import React, { useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import type { Node, Image, FileItem, Job, Event } from "./types";
import "./style.css";

const statusLabels: Record<string, string> = {
  queued: "排队中", scheduled: "已分配", preparing: "准备中", running: "运行中",
  succeeded: "成功", failed: "失败",
};
const active = (job: Job) => ["scheduled", "preparing", "running"].includes(job.status);
const date = (value: number) => new Date(value * 1000).toLocaleString("zh-CN", { hour12: false });
const size = (bytes: number) => bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} GB`
  : bytes >= 1024 ** 2 ? `${(bytes / 1024 ** 2).toFixed(1)} MB`
  : bytes >= 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${bytes} B`;
const memory = (mib: number) => `${(mib / 1024).toFixed(1)} GiB`;
const formatError = (x: unknown) => x instanceof Error ? x.message : String(x);
const API = "/api/v1";
type Page = "dashboard" | "images" | "files" | "jobs";
type IconName = Page | "plus" | "refresh" | "download" | "close" | "terminal" | "key" | "arrow";

function Icon({ name, sz = 20 }: { name: IconName; sz?: number }) {
  const paths: Record<IconName, React.ReactNode> = {
    dashboard: <><rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/></>,
    images: <><path d="m12 3 9 5-9 5-9-5 9-5Z"/><path d="m3 12 9 5 9-5M3 16l9 5 9-5"/></>,
    files: <><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v10H3Z"/><path d="M3 10h18"/></>,
    jobs: <><rect x="5" y="4" width="14" height="17" rx="2"/><path d="M9 4V2h6v2M9 9h6M9 13h6M9 17h3"/></>,
    plus: <path d="M12 5v14M5 12h14"/>,
    refresh: <><path d="M20 8a8 8 0 1 0 0 8M20 3v5h-5"/></>,
    download: <><path d="M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4"/></>,
    close: <path d="m6 6 12 12M18 6 6 18"/>,
    terminal: <><rect x="3" y="4" width="18" height="16" rx="2"/><path d="m7 9 3 3-3 3m6 0h4"/></>,
    key: <><circle cx="8" cy="9" r="4"/><path d="m11 12 8 8m-3-3 3-3m-5 1 2-2"/></>,
    arrow: <path d="m9 6 6 6-6 6"/>,
  };
  return <svg width={sz} height={sz} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">{paths[name]}</svg>;
}

function Badge({ status, label }: { status: string; label?: string }) {
  return <span className={`badge badge-${status}`}><i/>{label || statusLabels[status] || status}</span>;
}
function Gauge({ label, value, right, tone = "blue" }: { label: string; value: number; right: string; tone?: string }) {
  return <div className="gauge"><div className="gauge-label"><span>{label}</span><strong>{right}</strong></div>
    <div className="track"><span className={tone} style={{ width: `${Math.max(0, Math.min(value, 100))}%` }} /></div></div>;
}
function Empty({ text, sub }: { text: string; sub?: string }) {
  return <div className="empty"><div className="empty-icon">⌁</div><strong>{text}</strong>{sub && <p>{sub}</p>}</div>;
}
function Field({ title, children, hint }: { title: string; children: React.ReactNode; hint?: string }) {
  return <label className="field"><span>{title}</span>{children}{hint && <small>{hint}</small>}</label>;
}
function Modal({ title, children, close }: { title: string; children: React.ReactNode; close: () => void }) {
  return <div className="overlay" onMouseDown={e => { if (e.target === e.currentTarget) close(); }}>
    <section className="modal" role="dialog" aria-modal="true" aria-label={title}>
      <header><h2>{title}</h2><button className="icon-button" onClick={close} aria-label="关闭"><Icon name="close"/></button></header>
      {children}
    </section></div>;
}
function App() {
  const [page, setPage] = useState<Page>("dashboard");
  const [nodes, setNodes] = useState<Node[]>([]);
  const [images, setImages] = useState<Image[]>([]);
  const [files, setFiles] = useState<FileItem[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [connected, setConnected] = useState(false);
  const [updated, setUpdated] = useState<number | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [token, setToken] = useState(sessionStorage.getItem("evosched-token") || "");
  const [dialog, setDialog] = useState<"image" | "file" | "job" | "token" | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [filter, setFilter] = useState("all");
  const [busy, setBusy] = useState(false);
  const [search, setSearch] = useState("");

  const request = useCallback(async <T,>(url: string, init?: RequestInit): Promise<T> => {
    const headers = new Headers(init?.headers);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    if (init?.body && typeof init.body === "string") headers.set("Content-Type", "application/json");
    const response = await fetch(API + url, { ...init, headers });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(typeof body.detail === "string" ? body.detail : body.detail ? JSON.stringify(body.detail) : `HTTP ${response.status}`);
    }
    return (response.headers.get("content-type")?.includes("application/json") ? response.json() : response.text()) as Promise<T>;
  }, [token]);

  const refresh = useCallback(async () => {
    try {
      const [n, i, f, j] = await Promise.all([
        request<Node[]>("/nodes"), request<Image[]>("/images"), request<FileItem[]>("/files"), request<Job[]>("/jobs"),
      ]);
      setNodes(n); setImages(i); setFiles(f); setJobs(j); setUpdated(Date.now() / 1000);
      setConnected(true); setError("");
    } catch (e) { setConnected(false); setError(formatError(e)); }
  }, [request]);
  useEffect(() => { void refresh(); const t = setInterval(refresh, 3000); return () => clearInterval(t); }, [refresh]);
  useEffect(() => { if (!notice) return; const t = setTimeout(() => setNotice(""), 4000); return () => clearTimeout(t); }, [notice]);

  const download = async (file: FileItem) => {
    try {
      const r = await fetch(`${API}/files/${file.id}`, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
      if (!r.ok) throw new Error("下载失败");
      const url = URL.createObjectURL(await r.blob());
      const a = document.createElement("a"); a.href = url; a.download = file.name.split("/").pop() || file.name;
      a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { setNotice(formatError(e)); }
  };

  async function mutate(callback: () => Promise<unknown>, success: string) {
    setBusy(true);
    try { await callback(); setDialog(null); setNotice(success); await refresh(); }
    catch (e) { setNotice(formatError(e)); }
    finally { setBusy(false); }
  }
  const titles: Record<Page, string> = { dashboard: "资源概览", images: "镜像池", files: "文件管理", jobs: "任务调度" };
  const subtitles: Record<Page, string> = {
    dashboard: "实时查看节点健康状态、设备资源与调度活动。",
    images: "管理工作负载的容器镜像引用。节点按需拉取并缓存。",
    files: "统一上传和管理输入数据，提交任务时选择关联的文件。",
    jobs: "提交计算任务，跟踪资源分配、执行状态、日志和结果。",
  };
  const online = nodes.filter(n => n.online);
  const gpus = online.flatMap(n => n.resources.gpus);
  const reserved = online.reduce((sum, n) => sum + n.reserved_gpu_uuids.length, 0);
  const pending = jobs.filter(j => j.status === "queued").length;
  const running = jobs.filter(active).length;
  const currentJob = jobs.find(j => j.id === selected);
  const visibleJobs = jobs.filter(j => (filter === "all" || (filter === "active" ? active(j) : j.status === filter)) &&
    (!search || `${j.name} ${j.id} ${j.node_id || ""}`.toLowerCase().includes(search.toLowerCase())));
  const tableJobs = (entries: Job[]) => entries.length ? <div className="table-wrap"><table><thead><tr>
    <th>任务名称</th><th>状态</th><th>节点</th><th>资源需求</th><th>提交时间</th><th></th>
  </tr></thead><tbody>{entries.map(job => <tr key={job.id} onClick={() => setSelected(job.id)} className="click-row">
    <td><button className="text-button job-name" onClick={e => { e.stopPropagation(); setSelected(job.id); }}>{job.name}</button><small className="mono muted">{job.id.slice(0, 8)} · {job.executor === "mock" ? "模拟" : "Docker"}</small></td>
    <td><Badge status={job.status}/>{job.node_online === false && active(job) && <small className="warn">节点离线 · 保留资源</small>}</td>
    <td className="mono">{job.node_id || "—"}</td><td>{job.resources.cpu_cores} CPU · {job.resources.gpu_count} GPU</td>
    <td className="muted">{date(job.created_at)}</td><td><Icon name="arrow" sz={16}/></td>
  </tr>)}</tbody></table></div> : <Empty text="没有任务" sub="提交一个任务，调度状态将显示在这里。"/>;

  return <div className="app">
    <aside className="sidebar">
      <div className="brand"><div className="logo"><span/><span/><span/><span/></div><div><b>EvoSched</b><small>CONTROL PLANE</small></div></div>
      <div className="workspace"><span className="workspace-dot"/> LOCAL CLUSTER <span className="version">v0.0.1</span></div>
      <div className="nav-label">WORKSPACE</div>
      <nav>{(["dashboard", "images", "files", "jobs"] as Page[]).map(p => <button key={p} className={page === p ? "nav active" : "nav"} onClick={() => { setPage(p); setSearch(""); setFilter("all"); }}><Icon name={p}/><span>{titles[p]}</span>{p === "jobs" && pending > 0 && <i>{pending}</i>}</button>)}</nav>
      <div className="sidebar-foot"><p><span className={connected ? "status-led online" : "status-led offline"}/>{connected ? "Control Plane 在线" : "连接待确认"}</p><button className="token-button" onClick={() => setDialog("token")}><Icon name="key" sz={16}/> API Token</button><small>Agent-native infrastructure</small></div>
    </aside>
    <main className="main">
      <div className="topline"><span>工作空间 <span className="slash">/</span> {titles[page]}</span><span className="last"><span className={connected ? "status-led online" : "status-led offline"}/> {updated ? `更新于 ${new Date(updated * 1000).toLocaleTimeString("zh-CN", { hour12: false })}` : "正在连接"} <button className="icon-button" onClick={refresh} aria-label="刷新"><Icon name="refresh" sz={17}/></button></span></div>
      <div className="page-header"><div><div className="eyebrow">EVOSCHED / {page.toUpperCase()}</div><h1>{titles[page]}</h1><p>{subtitles[page]}</p></div>
        <button className="primary" onClick={() => setDialog(page === "images" ? "image" : page === "files" ? "file" : "job")}><Icon name="plus" sz={18}/>{page === "images" ? "添加镜像" : page === "files" ? "上传文件" : "提交任务"}</button></div>
      {error && <div className="alert">Control Plane 连接失败：{error} <button onClick={() => setDialog("token")}>配置 Token</button></div>}
      {page === "dashboard" && <>
        <div className="metrics">
          <div className="metric"><span>在线节点 <Icon name="dashboard" sz={17}/></span><strong>{online.length}<small> / {nodes.length}</small></strong><p>已注册计算节点</p></div>
          <div className="metric"><span>GPU 已分配 <Icon name="images" sz={17}/></span><strong>{reserved}<small> / {gpus.length}</small></strong><p>在线节点的 GPU</p></div>
          <div className="metric"><span>活动任务 <Icon name="terminal" sz={17}/></span><strong>{running}</strong><p>已分配、准备中及运行中</p></div>
          <div className="metric"><span>等待调度 <Icon name="jobs" sz={17}/></span><strong>{pending}</strong><p>进入任务队列</p></div>
        </div>
        <section className="panel"><div className="panel-title"><div><h2>节点资源</h2><p>实际用量与调度预留独立统计</p></div><span className="muted">{nodes.length} 个节点</span></div>
          {nodes.length ? <div className="node-grid">{nodes.map(n => <article className="node-card" key={n.node_id}>
            <div className="node-top"><div><h3>{n.name}</h3><span className="mono muted">{n.node_id}</span></div><Badge status={n.online ? n.ready ? "online" : "failed" : "offline"} label={n.online ? n.ready ? "在线" : "未就绪" : "离线"}/></div>
            <span className={`mode ${n.executor}`}>{n.executor === "mock" ? "SIMULATED NODE" : "DOCKER NODE"}</span>
            <Gauge label="CPU 使用率" value={n.resources.cpu_percent} right={`${n.resources.cpu_percent.toFixed(1)}%`}/>
            <Gauge label="内存使用率" value={100 * (1 - n.resources.memory_available_mib / n.resources.memory_total_mib)} right={`${memory(n.resources.memory_total_mib - n.resources.memory_available_mib)} / ${memory(n.resources.memory_total_mib)}`} tone="violet"/>
            <div className="reservation"><span>预留 <b>{n.reserved_cpu_cores}</b> CPU</span><span><b>{memory(n.reserved_memory_mib)}</b> 内存</span><span><b>{n.reserved_gpu_uuids.length}</b> GPU</span></div>
            <div className="gpu-list">{n.resources.gpus.length ? n.resources.gpus.map(g => <div className="gpu" key={g.uuid}><div><span>{g.name}</span><Badge status={n.reserved_gpu_uuids.includes(g.uuid) ? "running" : g.allocatable && n.online ? "online" : "offline"} label={n.reserved_gpu_uuids.includes(g.uuid) ? "已预留" : g.allocatable && n.online ? "可用" : "不可用"}/></div><Gauge label="显存" value={g.memory_total_mib ? 100 * g.memory_used_mib / g.memory_total_mib : 0} right={`${memory(g.memory_used_mib)} / ${memory(g.memory_total_mib)}`} tone="green"/><small className="mono muted">{g.uuid} · 利用率 {g.utilization_percent ?? "N/A"}%</small></div>) : <p className="muted small">未发现 GPU</p>}</div>
            {n.error && <p className="warn">{n.error}</p>}<small className="muted">心跳：{date(n.last_seen)}</small>
          </article>)}</div> : <Empty text="等待节点接入" sub="启动 Node Agent 后，节点及 GPU 资源会自动出现在这里。"/>}
        </section>
        <section className="panel"><div className="panel-title"><div><h2>最近任务</h2><p>任务状态和资源分配</p></div><button className="secondary" onClick={() => setPage("jobs")}>全部任务 <Icon name="arrow" sz={15}/></button></div>{tableJobs(jobs.slice(0, 6))}</section>
      </>}
      {page === "images" && <section className="panel"><div className="panel-title"><div><h2>镜像列表</h2><p>{images.length} 个镜像引用</p></div></div>{images.length ? <div className="table-wrap"><table><thead><tr><th>镜像</th><th>引用</th><th>描述</th><th>创建时间</th></tr></thead><tbody>{images.map(i => <tr key={i.id}><td><b>{i.name}</b><small className="mono muted">{i.id.slice(0, 8)}</small></td><td className="mono break">{i.reference}</td><td>{i.description || "—"}</td><td className="muted">{date(i.created_at)}</td></tr>)}</tbody></table></div> : <Empty text="镜像池为空" sub="添加 PyTorch、CUDA 或其他可用的 Docker 镜像引用。"/>}</section>}
      {page === "files" && <section className="panel"><div className="panel-title"><div><h2>输入文件</h2><p>{files.length} 个文件 · {size(files.reduce((s,f) => s+f.size_bytes, 0))}</p></div></div>{files.length ? <div className="table-wrap"><table><thead><tr><th>文件名</th><th>大小</th><th>SHA-256</th><th>上传时间</th><th></th></tr></thead><tbody>{files.map(f => <tr key={f.id}><td><b>{f.name}</b><small className="mono muted">{f.id.slice(0, 8)}</small></td><td>{size(f.size_bytes)}</td><td className="mono muted" title={f.sha256}>{f.sha256.slice(0, 16)}…</td><td className="muted">{date(f.created_at)}</td><td><button className="secondary" onClick={() => download(f)}><Icon name="download" sz={17}/>下载</button></td></tr>)}</tbody></table></div> : <Empty text="没有输入文件" sub="上传数据或脚本，之后在提交任务时选择它们。"/>}</section>}
      {page === "jobs" && <section className="panel"><div className="panel-title"><div><h2>任务列表</h2><p>{jobs.length} 个任务</p></div><div className="filters"><input placeholder="搜索任务..." value={search} onChange={e => setSearch(e.target.value)}/><select value={filter} onChange={e => setFilter(e.target.value)}><option value="all">全部状态</option><option value="queued">排队中</option><option value="active">活动中</option><option value="succeeded">成功</option><option value="failed">失败</option></select></div></div>{tableJobs(visibleJobs)}</section>}
      <footer>EVOSCHED · v0.0.1 <span>Minimal core · Pluggable scheduling</span></footer>
    </main>
    {notice && <div className="toast">{notice}<button className="icon-button" onClick={() => setNotice("")}><Icon name="close" sz={16}/></button></div>}
    {dialog === "image" && <Modal title="添加镜像" close={() => setDialog(null)}><form onSubmit={e => { e.preventDefault(); const f = new FormData(e.currentTarget); void mutate(() => request("/images", {method:"POST", body:JSON.stringify(Object.fromEntries(f))}), "镜像已添加"); }}><Field title="镜像名称"><input name="name" required placeholder="PyTorch CUDA"/></Field><Field title="镜像引用" hint="输入 Docker 镜像标签或 digest，例如 registry/path:tag"><input name="reference" required placeholder="nvidia/cuda:12.4.1-base-ubuntu22.04"/></Field><Field title="描述"><textarea name="description" rows={2} placeholder="用途及版本信息"/></Field><button className="primary full" disabled={busy}>添加</button></form></Modal>}
    {dialog === "file" && <Modal title="上传文件" close={() => setDialog(null)}><form onSubmit={e => { e.preventDefault(); const f = new FormData(e.currentTarget); void mutate(() => request("/files", {method:"POST", body:f}), "文件已上传"); }}><Field title="选择文件" hint="单文件上限默认 512 MiB"><input type="file" name="file" required/></Field><button className="primary full" disabled={busy}>上传</button></form></Modal>}
    {dialog === "job" && <JobForm close={() => setDialog(null)} images={images} files={files} nodes={nodes} busy={busy} submit={body => void mutate(async () => { const job = await request<Job>("/jobs", {method:"POST", body:JSON.stringify(body)}); setPage("jobs"); setSelected(job.id); }, "任务已提交")}/>}
    {dialog === "token" && <Modal title="API Token" close={() => setDialog(null)}><form onSubmit={e => { e.preventDefault(); const t = String(new FormData(e.currentTarget).get("token") || ""); setToken(t); sessionStorage.setItem("evosched-token",t); setDialog(null); }}><Field title="访问 Token" hint="仅在当前浏览器会话中保存；本地无 Token 模式可留空。"><input type="password" name="token" defaultValue={token}/></Field><button className="primary full">保存</button></form></Modal>}
    {currentJob && <JobDetail job={currentJob} request={request} download={download} close={() => setSelected(null)}/>}
  </div>;
}

function JobForm({ close, images, files, nodes, busy, submit }: { close: () => void; images: Image[]; files: FileItem[]; nodes: Node[]; busy: boolean; submit: (body: unknown) => void }) {
  const [chosen, setChosen] = useState<string[]>([]);
  const [executor, setExecutor] = useState(nodes.length && nodes.every(n => n.executor === "mock") ? "mock" : "docker");
  return <Modal title="提交计算任务" close={close}><form onSubmit={e => {
    e.preventDefault(); const f = new FormData(e.currentTarget);
    submit({name:f.get("name"),image_id:f.get("image"),command:f.get("command"),executor,input_file_ids:chosen,
      resources:{cpu_cores:Number(f.get("cpu")),memory_mib:Number(f.get("mem")),gpu_count:Number(f.get("gpu"))}});
  }}>
    <Field title="任务名称"><input name="name" required placeholder="GPU training job"/></Field>
    <Field title="执行方式"><select value={executor} onChange={e => setExecutor(e.target.value)}><option value="docker">Docker · 真实执行</option><option value="mock">Mock · 模拟，不执行命令</option></select></Field>
    {executor === "mock" && <div className="sim-note">模拟模式使用模拟 GPU 和模拟结果，不会在主机执行任何提交命令。输入 mock-fail 可测试失败流程。</div>}
    <Field title="任务镜像"><select name="image" required><option value="">选择镜像</option>{images.map(i => <option value={i.id} key={i.id}>{i.name} — {i.reference}</option>)}</select></Field>
    {!images.length && <p className="warn">请先在镜像池添加一个镜像。</p>}
    <Field title="执行命令" hint="容器工作目录为 /outputs，实际运行的命令由用户提供。"><textarea name="command" rows={3} required placeholder={executor === "mock" ? "mock-success" : "nvidia-smi && echo done > result.txt"} className="mono"/></Field>
    <div className="columns"><Field title="CPU 核心"><input name="cpu" type="number" min="0.1" step="0.1" defaultValue="1" required/></Field><Field title="内存 (MiB)"><input name="mem" type="number" min="1" defaultValue="512" required/></Field><Field title="GPU 数量"><input name="gpu" type="number" min="0" defaultValue="1" required/></Field></div>
    <Field title="选择输入文件" hint="容器内路径：/inputs/<文件 ID>/<文件名>。"><div className="choose-files">{files.length ? files.map(f => <label key={f.id} className="check"><input type="checkbox" checked={chosen.includes(f.id)} onChange={e => setChosen(e.target.checked ? [...chosen,f.id] : chosen.filter(id => id !== f.id))}/>{f.name}<small>{size(f.size_bytes)}</small></label>) : <small>尚无文件（可选）</small>}</div></Field>
    <button className="primary full" disabled={busy || !images.length}>提交任务</button>
  </form></Modal>;
}

function JobDetail({ job, request, download, close }: { job: Job; request: <T>(url: string, init?: RequestInit) => Promise<T>; download: (f: FileItem) => void; close: () => void }) {
  const [logs, setLogs] = useState("");
  const [outputs, setOutputs] = useState<FileItem[]>([]);
  const [events, setEvents] = useState<Event[]>([]);
  const [tab, setTab] = useState("logs");
  const [error, setError] = useState("");
  useEffect(() => {
    let mounted = true;
    const load = async () => {
      try {
        const [l,o,e] = await Promise.all([request<string>(`/jobs/${job.id}/logs`),request<FileItem[]>(`/jobs/${job.id}/outputs`), request<Event[]>(`/jobs/${job.id}/events`)]);
        if (mounted) { setLogs(l); setOutputs(o); setEvents(e); setError(""); }
      } catch(e) { if (mounted) setError(formatError(e)); }
    };
    void load(); const t = setInterval(load, 2000); return () => { mounted = false; clearInterval(t); };
  }, [job.id, request]);
  return <div className="overlay detail-overlay" onMouseDown={e => { if (e.target === e.currentTarget) close(); }}><section className="drawer" role="dialog" aria-modal="true" aria-label="任务详情">
    <header><div><div className="eyebrow">JOB / {job.id.slice(0, 8)}</div><h2>{job.name}</h2></div><button className="icon-button" onClick={close} aria-label="关闭"><Icon name="close"/></button></header>
    <div className="job-info"><Badge status={job.status}/><span className={`mode ${job.executor}`}>{job.executor === "mock" ? "SIMULATED" : "DOCKER"}</span>
      <div className="info-grid"><div><span>节点</span><b>{job.node_id || "未分配"}</b></div><div><span>资源</span><b>{job.resources.cpu_cores} CPU / {job.resources.memory_mib} MiB / {job.resources.gpu_count} GPU</b></div><div><span>镜像</span><b className="break">{job.image_reference}</b></div><div><span>退出码</span><b>{job.exit_code ?? "—"}</b></div></div>
      <div className="command mono">{job.command}</div>
      {job.gpu_uuids.length > 0 && <div className="muted small break">GPU: {job.gpu_uuids.join(", ")}</div>}
      {job.queue_reason && <div className="sim-note">{job.queue_reason}</div>}{job.error && <div className="alert">{job.error}</div>}
      {job.node_online === false && active(job) && <div className="alert">节点已离线，资源仍保留，等待节点重连并确认清理。</div>}
    </div>
    <nav className="tabs">{["logs","outputs","events"].map(t => <button key={t} onClick={() => setTab(t)} className={tab===t?"chosen":""}>{t==="logs"?"运行日志":t==="outputs"?`输出文件 (${outputs.length})`:"调度 Trace"}</button>)}</nav>
    <div className="detail-body">{error && <div className="alert">{error}</div>}
    {tab==="logs" && <pre className="terminal">{logs || "等待日志..."}</pre>}
    {tab==="outputs" && (outputs.length ? outputs.map(f => <div className="output-row" key={f.id}><div><b>{f.name}</b><small className="muted">{size(f.size_bytes)}</small></div><button className="secondary" onClick={()=>download(f)}><Icon name="download" sz={16}/>下载</button></div>) : <Empty text="没有输出文件"/>)}
    {tab==="events" && (events.length ? events.map(e => <details className="event" key={e.id}><summary><span className="event-dot"/><b>{e.type}</b><small>{date(e.at)}</small></summary><pre>{JSON.stringify(e.payload,null,2)}</pre></details>) : <Empty text="等待任务事件"/>)}
    </div>
  </section></div>;
}

createRoot(document.getElementById("root")!).render(<App />);

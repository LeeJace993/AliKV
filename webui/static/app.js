"use strict"
const $ = id => document.getElementById(id)
const all = s => [...document.querySelectorAll(s)]
const stamp = () => "ali-" + new Date().toISOString().replace(/[-:T]/g,"").slice(2,14)
const captions = {deploy:"管理 NoF 部署、盘数和服务状态",bench:"通过 node1 的本地 vLLM 回放轨迹",
    logs:"查看本轮日志、监控入口与回放汇总",setup:"确认本机免密登录方式与远端权限"}
const words = {inspect_images:"检查构建输入",build_images:"构建镜像",precheck:"预检", start:"启动服务", status:"实例状态", health:"健康检查", logs:"容器日志",
    stop:"停止服务", collect:"采集", run:"回放", cancel:"取消回放",ping:"检查连接"}
const images = {runtime_image:"Mooncake / SPDK", vllm_image:"vLLM / NoF"}
const layout = {disks_per_target:"SSD_COUNT / 每台", member_count:"每卷成员数",initial_count:"预建卷 / 分区",
    stripe_bytes:"Stripe (B)",extent_bytes:"Extent (B)",read_cache_mib:"ReadCache (MiB)"}
const replay = {batch:"批次名", count:"任务数", concurrency:"并发档位，用空格分隔"}
let inventory={}, imageWarnings={}, init, scene, state, pending=false, tab="deploy", polling, profiles={}
const el = (tag, text, cls) => {
    const item = document.createElement(tag)
    if (text !== undefined) item.textContent=text
    if (cls) item.className=cls
    return item
}
function message(msg, error=false) {
    $("message").textContent=msg
    $("message").classList.toggle("error",error)
}
async function api(action, data={}) {
    const res=await fetch("/api/action", {method:"POST", headers:{"Content-Type":"application/json",
        "X-AliKV":init.token}, body:JSON.stringify({action,...data})})
    const obj=await res.json()
    if (!res.ok) throw Error(obj.error)
    return obj
}
function field(parent,id,label,value,kind="text") {
    const wrap=el("label",label)
    const input=el(kind==="multi"?"textarea":"input")
    if (kind!=="multi") input.type=kind
    if (kind==="number") input.min=id==="read_cache_mib"?"0":"1"
    input.id=id
    input.value=value
    input.spellcheck=false
    wrap.append(input)
    parent.append(wrap)
}
function selectPage(name) {
    tab=name
    for(const btn of all("[data-tab]")) {
        const selected=btn.dataset.tab===name
        btn.classList.toggle("selected",selected)
        $(btn.dataset.tab).hidden=!selected
        if(selected) $("heading").textContent=btn.textContent
    }
    $("subhead").textContent=captions[name]
    $("context").hidden=name==="setup"
    $("tasks").hidden=!state || name==="setup"
}
function showImages() {
    const view=$("inventory"), roles=init.topology[scene].roles
    view.replaceChildren()
    for(const n of Object.keys(roles)) if(imageWarnings[n])
        view.append(el("pre",n+" · "+imageWarnings[n]))
    for (const [field,kind] of [["runtime_image","runtime"],["vllm_image","vllm"]]) {
        const nodes=Object.keys(roles).filter(n=>roles[n].includes(kind==="runtime"?"target":"vllm"))
        const refs=inventory[nodes[0]]||{}
        const choices=el("datalist")
        choices.id=field+"-choices"
        for(const ref of Object.keys(refs)) {
            if(nodes.every(n=>inventory[n]?.[ref]?.role===kind && inventory[n][ref].id===refs[ref].id)) {
                const option=el("option")
                option.value=ref
                choices.append(option)
            }
        }
        $(field).setAttribute("list", choices.id)
        view.append(choices)
        for(const n of nodes) {
            const found=inventory[n]?.[$(field).value.trim()]
            const status=!inventory[n]?"未检查":!found && imageWarnings[n]?"清单不完整":!found?"本机缺少，需构建或分发":
                found.id.slice(0,12)+(found.role===kind?" · 用途匹配":" · 未验证 NoF 用途")
            view.append(el("p",n+" · "+images[field]+" · "+status))
        }
    }
    for(const n of Object.keys(roles)) if(inventory[n]) {
        const details=el("details")
        details.append(el("summary",n+" 相关镜像列表"))
        details.append(el("pre",Object.entries(inventory[n]).map(([ref,item])=>
            ref+"  "+item.id.slice(0,12)+"  "+item.role).join("\n")||"没有匹配的镜像"))
        view.append(details)
    }
}
function draw(opts) {
    scene=opts.scenario
    const vseg=scene==="nof-vsegment-4node"
    $("tag").value=opts.tag
    all("[data-scene]").forEach(b=>b.classList.toggle("selected",b.dataset.scene===scene))
    for(const id of ["disk","nodes","pins","ports","images","tuning","replay"]) $(id).replaceChildren()
    $("pinBox").open=false
    for (const [node,roles] of Object.entries(init.topology[scene].roles)) {
        const row=el("div",undefined,"node"), host=el("div"), service=el("div",undefined,"roles")
        host.append(el("b",node),el("small",init.nodes[node]))
        for(const role of roles) service.append(el("span",role))
        const status=el("span","连接未检查","state")
        status.id="status-"+node
        row.append(host,service,status)
        field(row,"dev-"+node,"URMA 设备",opts.devices[node])
        $("nodes").append(row)
        if(roles.includes("target")) {
            field($("pins"),"pci-"+node,node,opts.disks[node].join(" "),"multi")
            if(opts.disks[node].length) $("pinBox").open=true
        }
    }
    for(const [k,label] of Object.entries(layout)) if(k in opts) field($("disk"),k,label,opts[k],"number")
    for(const [k,label] of Object.entries(images)) field($("images"),k,label,opts[k])
    showImages()
    for(const group of ["ports","tuning"]) for(const [k,v] of Object.entries(opts[group]))
        field($(group),group+"-"+k,k,v,"number")
    for(const [k,label] of Object.entries(replay)) field($("replay"),k,label,
        k==="concurrency"?opts[k].join(" "):opts[k],k==="count"?"number":"text")
    $("hint").textContent=(vseg?"bond 模式，设备填 auto 或 bonding_dev_0 等实际名称。":
        "raw 模式，设备填 auto 或 udma 开头的实际名称。VSegment 和 ReadCache 已关闭。")+
        " BDF 留空时按 PCI 地址顺序选取符合条件的整盘。"
    update()
}
function list(value) {return value.trim().split(/[\s,，]+/).filter(Boolean)}
function read() {
    const opts=structuredClone(init.profiles[scene])
    opts.tag=$("tag").value.trim()
    for(const k of Object.keys(layout)) if (k in opts) opts[k]=$(k).valueAsNumber
    for(const k of Object.keys(images)) opts[k]=$(k).value.trim()
    for(const k of Object.keys(opts.devices)) {
        const dev=$("dev-"+k).value.trim()
        const alias=scene==="nof-2node"?"raw":"bond"
        opts.devices[k]=!dev || dev===alias?"auto":dev
    }
    for(const k of Object.keys(opts.disks)) opts.disks[k]=list($("pci-"+k).value.toLowerCase())
    for(const group of ["ports","tuning"]) for(const k of Object.keys(opts[group]))
        opts[group][k]=$(group+"-"+k).valueAsNumber
    opts.count=$("count").valueAsNumber
    opts.concurrency=list($("concurrency").value).map(Number)
    opts.batch=$("batch").value.trim()
    return opts
}
function update() {
    const busy=pending || !!state?.busy, locked=!!state?.locked
    const hasService=locked && !state?.stopped
    $("diskSummary").textContent=Object.keys(init.profiles[scene].disks).length+" 台 Target · "+
        (Number($("disks_per_target").value)*Object.keys(init.profiles[scene].disks).length)+" 块盘"
    $("resume").hidden=busy || !state?.interrupted
    $("lock").textContent=locked?"部署配置已锁定":state?.checked?"预检通过":"可编辑"
    $("id").textContent=state?.config_id || ""
    $("config").disabled=$("tag").disabled=locked || busy
    for(const node of all("#nodes input")) node.disabled=locked||busy
    for(const node of all("#replay input")) node.disabled=busy
    for(const node of all("#history button,[data-scene],#new")) node.disabled=busy
    for(const btn of all("[data-act]")) {
        const a=btn.dataset.act
        btn.disabled=a==="cancel"?!(state?.busy && state.action==="run"):
            busy || (["precheck","inspect_images","build_images"].includes(a) && locked) || (a==="start" && (!state?.checked||locked)) ||
            (!["precheck","start","ping","inspect_images","build_images"].includes(a) && !hasService)
    }
    $("selection").hidden=!state || !Object.keys(state.selections).length
    $("tasks").hidden=!state || tab==="setup"
}
function results() {
    $("results").replaceChildren()
    const rows=Object.entries(state?.results || {})
    $("resultsFile").disabled=!rows.length
    if(!rows.length) $("results").append(el("p","完成回放后显示每档并发的结果。"))
    for(const [name, items] of rows) {
        const table=el("table"), header=el("tr")
        for(const title of ["并发","任务","请求记录","耗时 (s)","NoF 分配 (MiB)","Master 活动","错误"])
            header.append(el("th",title))
        table.append(header)
        for(const r of items) {
            const tr=el("tr")
            for(const val of [r.concurrency,r.count,r.request_records,Number(r.seconds).toFixed(2),
                    (Number(r.nof_allocated_bytes)/1048576).toFixed(1),r.mc_activity,r.errors])
                tr.append(el("td",val||"—"))
            table.append(tr)
        }
        $("results").append(el("h3",name),table)
    }
}
function showState(data, restore=false) {
    state=data.state
    $("history").replaceChildren()
    for(const tag of data.history) {
        const btn=el("button",tag)
        btn.onclick=async()=>{try{showState(await api("state",{tag}),true); selectPage("deploy")}catch(e){message(e.message,true)}}
        $("history").append(btn)
    }
    if(state) {
        if(restore) draw(state.options)
        const failed=Object.values(state.nodes).some(r=>r.status==="失败")
        message(words[state.action]+" · "+state.message, failed || (state.action==="precheck" && !state.busy && !state.checked))
        $("taskName").textContent=words[state.action]+" · "+state.options.tag
        $("taskStatus").textContent=state.message
        $("taskLogs").replaceChildren()
        $("disks").replaceChildren()
        for(const [node,bdfs] of Object.entries(state.selections)){
            if(bdfs.length) $("disks").append(el("b",node+" · "+bdfs.length+" 块"),el("code",bdfs.join("  ")))
        }
        for(const [node,row] of Object.entries(state.nodes)) {
            const pre=el("pre",row.log||"等待节点返回…")
            $("taskLogs").append(el("b",node+" · "+row.status),pre)
            pre.scrollTop=pre.scrollHeight
            if($("status-"+node)) $("status-"+node).textContent=words[state.action]+" · "+row.status
        }
        $("links").replaceChildren()
        for(const key of ["grafana","prometheus","master","vllm"]){
            const a=el("a",key+" ↗")
            a.href=state[key]; a.target="_blank"; a.rel="noreferrer"
            $("links").append(a)
        }
    }
    results()
    update()
    clearTimeout(polling)
    if(state?.busy) polling=setTimeout(poll,1000)
}
async function poll(){
    try {showState(await api("state"))}
    catch(e){message("无法获取任务状态，正在重试。"+e.message,true);polling=setTimeout(poll,3000)}
}
function download(name,obj) {
    const a=el("a")
    a.download=name
    a.href=URL.createObjectURL(new Blob([JSON.stringify(obj,null,2)],{type:"application/json"}))
    a.click()
    setTimeout(()=>URL.revokeObjectURL(a.href),5000)
}
async function act(action) {
    const options=state?.locked && !["run","ping"].includes(action) ? state.options : read()
    let confirmation=""
    if(action==="build_images") {
        const tags=init.profiles[scene]
        if(!confirm("在 node1 写入 Docker 构建缓存及以下镜像，已有同名标签时会停止。\n"+
            tags.runtime_image+"\n"+tags.vllm_image+"\n不会启动业务服务或接管磁盘，也不会自动分发。继续？")) return
        confirmation=options.tag
        inventory={}
        imageWarnings={}
        showImages()
    }
    if(["start","stop"].includes(action)) {
        const warning=action==="start"?"即将接管预检选中的测试盘。压测会覆盖数据。":"将依次停止本轮服务并恢复本轮接管的盘。"
        if(!confirm(warning+"\n轮次 "+options.tag+"\n"+$("diskSummary").textContent+"\n确认继续？")) return
        confirmation=options.tag
    }
    pending=true;update()
    try {
        message("正在"+words[action]+"…")
        const data=await api(action,{options,confirmation})
        if(action==="ping"){
            inventory=data.inventory||{}
            imageWarnings=data.image_warnings||{}
            showImages()
            for(const [node,text] of Object.entries(data.connections)){
                $("status-"+node).textContent=text
                $("status-"+node).className=text==="在线"?"state good":"state"
            }
            const failed=Object.keys(data.connections).filter(n=>data.connections[n]!=="在线")
            const notices=[]
            if(failed.length) notices.push(failed.join("、")+" 未就绪，请查看节点提示。")
            for(const [node,warning] of Object.entries(imageWarnings))
                notices.push(node+" 镜像清单异常，"+warning)
            message(notices.join(" ")||"已检查当前场景的节点连接。",notices.length>0)
        } else if(action==="cancel") message(data.message)
        else {
            showState(data)
            if(action==="logs") selectPage("logs")
        }
    } catch(e) {message(e.message,true)}
    finally {pending=false;update()}
}
function fresh(sceneName, opts=null){
    state=null
    draw({...structuredClone(opts || profiles[sceneName] || init.profiles[sceneName]),tag:stamp()})
    $("links").replaceChildren()
    results()
    const missing=Object.keys(init.topology[sceneName].roles).filter(n=>init.connections[n].key_exists===false)
    if(missing.length) message(missing.join("、")+" 未找到本机 SSH 私钥，请在「连接设置」核对路径。",true)
    else message("先检查连接，再执行预检。只访问当前场景的节点。")
    selectPage("deploy")
}
async function boot() {
    init=await (await fetch("/api/init")).json()
    $("port").textContent=location.port
    $("sshSource").textContent=init.settings
    $("destinations").textContent=Object.entries(init.connections).map(([node,c])=>{
        const key=c.private_key ? c.private_key+(c.key_exists?" （文件存在）":" （文件不存在）") : "由 OpenSSH 选择"
        return [node+"  →  "+c.destination+"    端口 "+(c.port ?? "由 OpenSSH 选择"),
            "私钥    "+key,
            "超时    "+c.connect_timeout+" 秒    权限    "+(c.sudo?"免密 sudo":"登录用户")].join("\n")
    }).join("\n\n")
    for(const b of all("[data-tab]")) b.onclick=()=>selectPage(b.dataset.tab)
    for(const b of all("[data-scene]")) b.onclick=()=>{if(scene!==b.dataset.scene)fresh(b.dataset.scene)}
    for(const b of all("[data-act]")) b.onclick=()=>act(b.dataset.act)
    $("resume").onclick=async()=>{
        try{showState(await api("resume",{tag:state.options.tag}),true)}catch(e){message(e.message,true)}
    }
    $("new").onclick=()=>fresh(scene,{...read(),batch:"replay"})
    $("download").onclick=async()=>{
        try {download(scene+".json",(await api("plan",{options:read()})).config)}
        catch(e) {message(e.message,true)}
    }
    $("resultsFile").onclick=()=>download(state.options.tag+"-results.json",state.results)
    document.addEventListener("input",e=>{
        if(!e.target.closest("#replay")){
            if(state?.checked) message("配置已更改，请重新预检。")
            state=null
            $("links").replaceChildren()
            results()
        }
        if(e.target.closest("#images")) showImages()
        profiles[scene]=read()
        update()
    })
    fresh("nof-2node")
    showState(await api("state"),true)
}
boot().catch(e=>message(e.message,true))

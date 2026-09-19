"use strict";
(() => {
  const payload = JSON.parse(document.getElementById("data").textContent);
  const study = payload.graph;
  const $ = id => document.getElementById(id);
  for (const name of payload.collections) study[name] = Object.assign(Object.create(null), study[name]);
  const records = Object.assign(Object.create(null), ...payload.collections.map(name => study[name]));
  for (const model of Object.values(payload.model_views)) for (const item of [...model.nodes, ...model.links]) records[item.id] = item;
  const make = (tag, text, className) => {
    const element = document.createElement(tag);
    if (text !== undefined) element.textContent = text;
    if (className) element.className = className;
    return element;
  };
  const status = item => [payload.status_labels[item.status || "unverified"] || item.status, item.needs_review ? "需要复核" : "", item.stale ? "已失效" : "", item.retired ? "已撤回" : ""].filter(Boolean).join(" / ");
  const title = item => item.label || item.title || item.basis || item.question || item.id;
  const matchesQuery = (item, query) => (item.id + " " + title(item) + " " + (item.detail || "")).toLowerCase().includes(query);
  let focus = payload.initial_focus || null, visible = new Set(), showAll = false, fitMode = true;
  $("view").value = payload.initial_view || "reasoning";
  function activeView() {
    if ($("view").value === "causal" && payload.model_views[$("witness").value]) return payload.model_views[$("witness").value];
    return (payload.branch_views[$("branch").value] || payload.views)[$("view").value];
  }
  function option(value, label) { const item = make("option", label); item.value = value; return item; }
  function compare() {
    const pane = $("comparison"); pane.replaceChildren();
    const calculation = study.computations[$("computation").value];
    if (!calculation) { pane.append(make("p", "选择分析分支与计算结果，检查条件、结果等级及事实与干预的对照。", "muted")); return; }
    const result = calculation.result;
    pane.append(make("strong", payload.level_labels[result.level] + " · " + JSON.stringify(result.values)));
    pane.append(make("p", `搜索 ${result.enumeration_status}；结果 ${result.result_status}；依据 ${result.verification_kind}；输入版本 ${calculation.input_revision}`, "muted"));
    pane.append(make("p", "结论仅限声明的候选方程与接受条件。一个见证不代表全部机制。"));
    const branch = study.branches[calculation.branch_id];
    for (const id of branch.acceptance_ids) pane.append(button("接受前提：" + id + " · " + title(records[id]), () => inspect(id)));
    if (calculation.scenario_id) pane.append(button("条件性情景：" + calculation.scenario_id, () => inspect(calculation.scenario_id)));
    const model = payload.model_views[$("witness").value];
    if (!model) return;
    pane.append(make("p", "背景：" + JSON.stringify(model.witness.background)));
    pane.append(make("p", "事实世界值属于当前相容见证；未记录的变量取值不构成新增观测。", "muted"));
    const table = make("table"), header = make("tr");
    for (const label of ["变量", "事实", "干预后"]) header.append(make("th", label));
    table.append(header);
    for (const [name, value] of Object.entries(model.witness.factual)) {
      const row = make("tr"); for (const cell of [name, String(value), String(model.witness.counterfactual[name])]) row.append(make("td", cell)); table.append(row);
    }
    pane.append(table);
    for (const equation of model.equations) {
      pane.append(make("p", "所选方程：" + equation.id + " → " + equation.target));
      for (const id of [...(equation.assumption_ids || []), ...(equation.evidence_ids || []), ...(equation.acceptance_ids || [])])
        pane.append(button("方程依据：" + id + " · " + title(records[id]), () => inspect(id)));
    }
  }
  function updateWitness() {
    $("witness").replaceChildren(option("", "未选择"));
    const choices = Object.entries(payload.model_views).filter(([, model]) => model.computation_id === $("computation").value);
    for (const [id, model] of choices) $("witness").append(option(id, model.witness.id + " · " + JSON.stringify(model.witness.equations)));
    $("witness").value = choices.length ? choices[0][0] : "";
    if (choices.length) $("view").value = "causal";
    focus = null; resetVisible(); compare(); draw();
  }
  function updateComputations(initial = "") {
    $("computation").replaceChildren(option("", "未选择"));
    for (const item of payload.answer.computations) if (!$("branch").value || item.branch_id === $("branch").value)
      $("computation").append(option(item.id, item.branch_id + " · " + item.outcome + " · " + payload.level_labels[item.result.level]));
    $("computation").value = initial;
    updateWitness();
  }
  const svgElement = (tag, attrs = {}, text) => {
    const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, value);
    if (text !== undefined) element.textContent = text;
    return element;
  };
  function button(text, action) {
    const result = make("button", text, "entry"); result.addEventListener("click", action); return result;
  }
  function sourceLink(locator) {
    try {
      const url = new URL(locator);
      if (["http:", "https:"].includes(url.protocol)) {
        const link = make("a", locator); link.href = url.href; link.target = "_blank"; link.rel = "noopener noreferrer"; return link;
      }
    } catch (_) { /* Local/unknown locators remain inert text. */ }
    const wrap = make("div", locator);
    const copy = button("复制定位", async () => {
      try { await navigator.clipboard.writeText(locator); copy.textContent = "已复制"; }
      catch (_) { copy.textContent = "请选中上方定位手动复制"; }
    }); wrap.append(copy); return wrap;
  }
  function evidenceCard(id) {
    const item = study.evidence[id]; if (!item) return make("p", "没有该证据记录");
    const card = make("div", undefined, "card");
    card.append(make("strong", id + (item.retired ? " · 已撤回" : "")), make("p", item.excerpt, "excerpt"));
    const source = study.sources[item.source_id];
    card.append(make("p", source.id + " · " + source.title + (source.retired ? " · 来源已撤回" : "")), sourceLink(source.locator));
    card.append(make("p", "发布主体：" + (source.publisher || "未知") + "；发布时间：" + (source.published_at || "未知"), "muted"));
    card.append(make("p", "具体定位：" + item.locator + "；采集：" + item.collected_at, "muted"));
    if (source.origin_group) card.append(make("p", "同源组：" + source.origin_group, "tag"));
    return card;
  }
  function inspect(id) {
    const item = records[id]; if (!item) return;
    const pane = $("details"); pane.replaceChildren();
    pane.append(make("h3", id + " · " + title(item)), make("p", status(item), "tag"));
    const fieldLabels = {detail:"说明",basis:"依据",confidence_reason:"可信程度依据",time_start:"开始时间",time_end:"结束时间",next_step:"补证方向",superseded_by:"替代记录",rationale:"接受理由",statement:"陈述",scope:"适用范围",horizon:"时域",mechanism:"机制",conditions:"条件",constraints:"接受的约束",assignments:"干预赋值",verification_indicators:"后续核验",coverage:"查询覆盖",response:"响应",reason:"处置理由"};
    for (const [key, label] of Object.entries(fieldLabels)) if (item[key]) pane.append(make("p", label + "：" + (typeof item[key] === "object" ? JSON.stringify(item[key]) : item[key])));
    if (item.premise_ids) {
      pane.append(make("p", "以下前提共同成立，才支持结论："));
      for (const key of [...item.premise_ids, item.conclusion_id]) pane.append(button(key + " · " + title(records[key]), () => select(key)));
    }
    if (item.from_id) for (const key of [item.from_id, item.to_id]) pane.append(button(key + " · " + title(records[key]), () => select(key)));
    let evidence = item.evidence_ids || [];
    if (study.evidence[id]) evidence = [id];
    if (study.sources[id]) evidence = Object.keys(study.evidence).filter(key => study.evidence[key].source_id === id);
    pane.append(make("p", "关联证据", "section-label"));
    if (!evidence.length) pane.append(make("p", "未直接关联证据；请检查前提、其他支持路径或待补证据。", "muted"));
    for (const key of evidence) pane.append(evidenceCard(key));
    for (const key of item.opposing_evidence_ids || []) {pane.append(make("p", "反对材料")); pane.append(evidenceCard(key));}
    for (const key of item.assumption_ids || []) pane.append(button("假设：" + key + " · " + title(records[key]), () => inspect(key)));
    for (const ref of item.dependency_refs || []) pane.append(make("p", "依据版本：" + ref.id + "@" + ref.version, "muted"));
    const linked = Object.values(study.relations).filter(link => link.from_id === id || link.to_id === id);
    for (const link of linked) pane.append(button(link.id + " · " + payload.relation_labels[link.kind] + " · " + status(link), () => inspect(link.id)));
    for (const inference of Object.values(study.inferences)) if (inference.conclusion_id === id || inference.premise_ids.includes(id))
      pane.append(button(inference.id + " · 联合推断 · " + status(inference), () => inspect(inference.id)));
  }
  function select(id) {
    focus = id;
    const current = activeView();
    if (!current.nodes.some(n => n.id === id)) {
      const target = ["reasoning","causal","timeline"].find(name => payload.views[name].nodes.some(n => n.id === id));
      if (target) $("view").value = target;
    }
    showAll = false; resetVisible(); inspect(id); draw();
  }
  function resetVisible() {
    const data = activeView();
    const valid = new Set(data.nodes.map(n => n.id));
    let roots = focus && valid.has(focus) ? [focus] : study.main_claim_ids.filter(id => valid.has(id));
    if (!roots.length) roots = data.nodes.slice(0, 5).map(n => n.id);
    if (data.witness) roots = data.nodes.map(node => node.id);
    visible = new Set(roots);
    for (let pass = 0; pass < 2; pass++) expandNeighborhood(data);
    includeJointArguments(data, visible);
  }
  function expandNeighborhood(data) {
    const old = new Set(visible);
    for (const link of data.links) if (old.has(link.from_id) || old.has(link.to_id)) {
      visible.add(link.from_id); visible.add(link.to_id);
    }
  }
  function includeJointArguments(data, ids) {
    // Use the supplied semantic projection, never reconstruct arguments from raw records.
    // A displayed junction is indivisible: retain all its premises, conclusion and edges.
    const junctions = new Set(data.nodes.filter(n => n.kind === "inference" && ids.has(n.id)).map(n => n.id));
    const requiredLinks = new Set();
    for (const link of data.links) if (junctions.has(link.record_id) && ["premise", "conclusion"].includes(link.kind)) {
      ids.add(link.from_id); ids.add(link.to_id); requiredLinks.add(link.id);
    }
    return requiredLinks;
  }
  function layout(nodes, links) {
    const ids = new Set(nodes.map(n => n.id)), layers = {}, degree = {}, children = {};
    for (const id of ids) { layers[id] = 0; degree[id] = 0; children[id] = new Set(); }
    for (const edge of links) if (ids.has(edge.from_id) && ids.has(edge.to_id) && !children[edge.from_id].has(edge.to_id)) {
      children[edge.from_id].add(edge.to_id); degree[edge.to_id]++;
    }
    const queue = Object.keys(degree).filter(id => !degree[id]).sort();
    while (queue.length) {
      const id = queue.shift();
      for (const next of children[id]) { layers[next] = Math.max(layers[next], layers[id] + 1); if (--degree[next] === 0) queue.push(next); }
    }
    const positions = {}, rows = {};
    for (const node of nodes) {
      const layer = layers[node.id], row = rows[layer] || 0; rows[layer] = row + 1;
      positions[node.id] = {x: 24 + layer * 290, y: 32 + row * 130};
    }
    return positions;
  }
  function draw() {
    const data = activeView(), query = $("search").value.toLowerCase(), state = $("status").value;
    const relation = $("relation").value;
    const matchingArguments = new Set(data.links.filter(l => l.kind === relation).map(l => l.record_id));
    let nodes = data.nodes.filter(n => (showAll || visible.has(n.id)) && (!query || matchesQuery(n, query))
      && (!relation || n.kind !== "inference" || matchingArguments.has(n.id)));
    const ids = new Set(nodes.map(n => n.id));
    let links = data.links.filter(l => ids.has(l.from_id) && ids.has(l.to_id) && (!relation || l.kind === relation));
    if (state) {
      const matches = item => state === "review" ? item.needs_review : (item.status || "unverified") === state;
      links = links.filter(matches);
      const endpoints = new Set(links.flatMap(link => [link.from_id, link.to_id]));
      nodes = nodes.filter(node => matches(node) || endpoints.has(node.id));
    }
    // Search and filters select arguments; they must not split a surviving junction.
    const displayedIds = new Set(nodes.map(n => n.id));
    const requiredLinks = includeJointArguments(data, displayedIds);
    const linkIds = new Set(links.map(l => l.id));
    nodes = data.witness ? data.nodes : data.nodes.filter(n => displayedIds.has(n.id));
    links = data.witness ? data.links : data.links.filter(l => linkIds.has(l.id) || requiredLinks.has(l.id));
    const positions = layout(nodes, links), svg = $("graph"); svg.replaceChildren();
    const defs = svgElement("defs"), marker = svgElement("marker", {id:"arrow", viewBox:"0 0 10 10", refX:9, refY:5, markerWidth:7, markerHeight:7, orient:"auto-start-reverse"});
    marker.append(svgElement("path", {d:"M 0 0 L 10 5 L 0 10 z", fill:"#779187"})); defs.append(marker); svg.append(defs);
    const width = Math.max(720, ...Object.values(positions).map(p => p.x + 260));
    const height = Math.max(360, ...Object.values(positions).map(p => p.y + 130));
    if (fitMode) $("zoom").value = Math.max(40, Math.min(100, Math.floor(100 * ($("viewport").clientWidth - 8) / width)));
    svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
    svg.style.width = width * Number($("zoom").value) / 100 + "px";
    svg.style.height = height * Number($("zoom").value) / 100 + "px";
    for (const link of links) {
      const a = positions[link.from_id], b = positions[link.to_id];
      const group = svgElement("g", {class:"edge", tabindex:0, role:"button", "aria-label":link.label + " " + status(link)});
      group.append(svgElement("path", {d:`M${a.x+220},${a.y+45} C${a.x+260},${a.y+45} ${b.x-40},${b.y+45} ${b.x},${b.y+45}`,
        fill:"none", stroke:link.kind === "refutes" ? "#a55343" : "#779187", "stroke-width":2, "marker-end":"url(#arrow)",
        "stroke-dasharray":!["supported","computed"].includes(link.status) || link.needs_review ? "5 4" : "none"}));
      group.append(svgElement("text", {x:(a.x+220+b.x)/2, y:(a.y+b.y)/2+28, "text-anchor":"middle"}, link.label));
      group.append(svgElement("title", {}, link.id + " · " + status(link) + " · " + link.basis));
      const act = () => inspect(link.record_id || link.id); group.addEventListener("click", act); group.addEventListener("keydown", e => {if(e.key === "Enter") act();}); svg.append(group);
    }
    for (const node of nodes) {
      const p = positions[node.id], group = svgElement("g", {class:"node", tabindex:0, role:"button", "aria-label":title(node)});
      if (node.kind === "inference") group.append(svgElement("polygon", {points:`${p.x+110},${p.y} ${p.x+220},${p.y+45} ${p.x+110},${p.y+90} ${p.x},${p.y+45}`, fill:"#edf3fb", stroke:"#59728f"}));
      else group.append(svgElement("rect", {x:p.x,y:p.y,width:220,height:90,rx:9,fill:node.needs_review ? "#fff6e8" : "#fff",stroke:focus === node.id ? "#146f59" : "#a9bfb3"}));
      group.append(svgElement("text", {x:p.x+12,y:p.y+20}, node.id));
      group.append(svgElement("text", {x:p.x+12,y:p.y+43}, Array.from(title(node)).slice(0,16).join("") + (Array.from(title(node)).length > 16 ? "…" : "")));
      group.append(svgElement("text", {x:p.x+12,y:p.y+68}, status(node)));
      group.append(svgElement("title", {}, title(node)));
      group.addEventListener("click", () => {focus=node.id; inspect(node.id); draw();});
      group.addEventListener("keydown", e => {if(e.key === "Enter") {focus=node.id; inspect(node.id); draw();}}); svg.append(group);
    }
    $("counts").textContent = `显示 ${nodes.length} / ${data.nodes.length} 个节点，${links.length} / ${data.links.length} 条关系。证据 ${Object.keys(study.evidence).length} 条。侧栏保留全部争议与缺口。`;
    $("matches").replaceChildren();
    if (query) for (const item of Object.values(study.nodes).filter(n => matchesQuery(n, query)).slice(0,20)) {
      const match = button(item.id + " " + title(item), () => {$("search").value=""; $("status").value=""; select(item.id);}); $("matches").append(match);
    }
  }
  $("title").textContent = study.title; $("question").textContent = study.question;
  $("meta").textContent = `范围：${study.scope} · 深度：${study.depth} · 资料截止：${study.as_of || "未知"} · 版本：${study.revision} · 生成：${payload.generated_at}`;
  $("investigation-status").textContent = "停止原因：" + (payload.answer.stop_reason || "尚未结束") + "；关键未完成任务：" + payload.answer.status.critical_task_ids.join(", ") + "；失效计算：" + payload.answer.status.stale_result_ids.join(", ");
  for (const branch of Object.values(study.branches)) if (!branch.retired && !branch.stale) $("branch").append(option(branch.id, branch.label));
  $("branch").value = payload.initial_branch;
  $("branch").addEventListener("change", () => updateComputations());
  $("computation").addEventListener("change", updateWitness);
  $("witness").addEventListener("change", () => {focus = null; resetVisible(); compare(); draw();});
  for (const id of study.main_claim_ids) $("claims").append(button(id + " · " + title(records[id]) + " · " + status(records[id]), () => select(id)));
  for (const [value, label] of Object.entries(payload.relation_labels)) {const option = make("option", label); option.value=value; $("relation").append(option);}
  for (const item of Object.values(records)) if (item.stale || item.needs_review || item.kind === "refutes" || ["disputed","refuted"].includes(item.status) || study.questions[item.id] || study.gaps[item.id]) {
    const entry = button(item.id + " · " + title(item) + " · " + (study.questions[item.id] ? (item.status === "resolved" ? "已解决" : "待解决") : status(item)), () => inspect(item.id));
    entry.classList.add("issue"); $("issues").append(entry);
  }
  for (const change of study.history.slice().reverse()) $("history").append(make("p", change.at + " · " + change.reason + " · 版本 " + change.revision + " · 变更 " + change.changed_ids.join(", "), "muted"));
  $("view").addEventListener("change", () => {showAll=false; $("relation").value=""; resetVisible(); draw();});
  for (const id of ["status","relation","search"]) $(id).addEventListener("input", draw);
  $("zoom").addEventListener("input", () => {fitMode=false; draw();});
  $("fit").addEventListener("click", () => {fitMode=true; draw();});
  window.addEventListener("resize", () => {if(fitMode) draw();});
  $("all").addEventListener("click", () => {showAll=true; draw();});
  $("expand").addEventListener("click", () => {
    const data = activeView();
    expandNeighborhood(data); includeJointArguments(data, visible); draw();
  });
  const initialFocus = focus;
  updateComputations(payload.initial_computation);
  if (!payload.initial_computation) focus = initialFocus;
  resetVisible(); draw(); if(focus) inspect(focus); else if(study.main_claim_ids.length) inspect(study.main_claim_ids[0]);
})();

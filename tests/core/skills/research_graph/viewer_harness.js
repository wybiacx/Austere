// Execute the exported reader with a minimal DOM; capture actual SVG output and UI events.
const fs = require("node:fs");
const vm = require("node:vm");
const {html, actions = []} = JSON.parse(fs.readFileSync(0, "utf8"));

class Element {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.attributes = {};
    this.listeners = {};
    this.style = {};
    this.value = "";
    this.textContent = "";
    this.clientWidth = 1000;
    this.classList = {add: () => {}};
  }
  append(...children) { this.children.push(...children); }
  replaceChildren(...children) { this.children = children; }
  setAttribute(key, value) { this.attributes[key] = value; }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  dispatch(name) { for (const callback of this.listeners[name] || []) callback({key: "Enter"}); }
}

const elements = new Map([...html.matchAll(/\bid="([^"]+)"/g)].map(match => [match[1], new Element("element")]));
elements.get("data").textContent = html.match(/<script type="application\/json" id="data">([\s\S]*?)<\/script>/)[1];
const document = {
  getElementById: id => {
    if (!elements.has(id)) throw new Error("Unknown element: " + id);
    return elements.get(id);
  },
  createElement: tag => new Element(tag),
  createElementNS: (_, tag) => new Element(tag),
};
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];
vm.runInNewContext(script, {document, window: {addEventListener: () => {}}, URL}, {timeout: 3000});

function snapshot() {
  const textOf = element => element.textContent + " " + element.children.map(textOf).join(" ");
  const groups = elements.get("graph").children;
  return {
    nodes: groups.filter(g => g.attributes.class === "node").map(g => ({
      id: g.children.find(child => child.tag === "text").textContent,
      text: g.children.filter(child => child.tag === "text").map(child => child.textContent).join(" · "),
    })),
    links: groups.filter(g => g.attributes.class === "edge").map(g => ({
      id: g.children.find(child => child.tag === "title").textContent.split(" · ")[0],
      text: g.children.find(child => child.tag === "text").textContent,
    })),
    counts: elements.get("counts").textContent,
    comparison: textOf(elements.get("comparison")),
    branch: elements.get("branch").value,
    computation: elements.get("computation").value,
  };
}
const snapshots = [snapshot()];
for (const action of actions) {
  const element = elements.get(action.id);
  if (Object.hasOwn(action, "value")) element.value = action.value;
  if (Object.hasOwn(action, "child")) element.children[action.child].dispatch(action.event || "click");
  else element.dispatch(action.event || "click");
  snapshots.push(snapshot());
}
process.stdout.write(JSON.stringify(snapshots));

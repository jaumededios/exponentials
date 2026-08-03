const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const element = {
  addEventListener() {},
  append() {},
  value: "",
};
const location = new URL(
  "https://jaume.dedios.cat/exponentials/math.CA/",
);
const context = {
  URL,
  console,
  document: {
    body: {},
    getElementById() {
      return element;
    },
    scripts: [
      { src: "https://cdn.plot.ly/plotly-2.35.2.min.js" },
      { src: "https://jaume.dedios.cat/exponentials/app.js" },
    ],
  },
  fetch() {
    return new Promise(() => {});
  },
  window: {
    addEventListener() {},
    history: { pushState() {} },
    location,
  },
};

vm.createContext(context);
vm.runInContext(
  fs.readFileSync("site/exponentials/app.js", "utf8"),
  context,
);

const series = { all: {}, "math.CA": {}, "math.AG": {} };
assert.equal(context.selectedFromPath(series), "math.CA");
assert.equal(
  context.urlForSeries("math.AG").pathname,
  "/exponentials/math.AG",
);
assert.equal(context.urlForSeries("all").pathname, "/exponentials/");

context.window.location = new URL(
  "https://jaume.dedios.cat/exponentials/not-a-category/",
);
assert.equal(context.selectedFromPath(series), "all");

console.log("app route tests passed");

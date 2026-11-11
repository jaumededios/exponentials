const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const element = {
  addEventListener() {},
  append() {},
  getBoundingClientRect() { return { width: 1000 }; },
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
      { src: "https://jaume.dedios.cat/exponentials/app.js?v=2010-history" },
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

const payload = {
  weeks: ["2010-01-04", "2026-11-02"],
  default_view_start_date: "2021-05-03",
};
const plain = (value) => JSON.parse(JSON.stringify(value));
assert.deepEqual(plain(context.defaultRange(payload)), ["2021-05-03", "2026-11-09"]);
assert.deepEqual(plain(context.fullRange(payload.weeks)), ["2010-01-04", "2026-11-09"]);
assert.deepEqual(plain(context.trailingRange(payload.weeks, 10)), ["2016-11-09", "2026-11-09"]);
assert.deepEqual(plain(context.trailingRange(["2025-01-06", "2026-11-02"], 10)), ["2025-01-06", "2026-11-09"]);
assert.deepEqual(plain(context.trailingRange(["2010-01-04", "2016-02-22"], 1)), ["2015-02-28", "2016-02-29"]);
const buttons = plain(context.rangeButtons(payload));
assert.deepEqual(buttons.map((button) => button.label), ["2021+", "1Y", "3Y", "5Y", "10Y", "All"]);
assert.deepEqual(buttons.find((button) => button.label === "10Y").args, [{ "xaxis.range": ["2016-11-09", "2026-11-09"], "xaxis.autorange": false }]);
assert.deepEqual(buttons.find((button) => button.label === "All").args, [{ "xaxis.range": ["2010-01-04", "2026-11-09"], "xaxis.autorange": false }]);
// Button targets are explicit data-relative ranges, independent of prior zoom.
element._fullLayout = { xaxis: { range: ["2012-01-01", "2013-01-01"] } };
assert.deepEqual(plain(context.rangeButtons(payload)), buttons);
console.log("history range tests passed");

const siteData = JSON.parse(fs.readFileSync("site/exponentials/data/series.json", "utf8"));
context.testPayload = siteData;
let rendered;
context.Plotly = {
  react(chart, traces, layout) {
    rendered = { traces, layout };
    return { then() {} };
  },
};
vm.runInContext("state.data = testPayload; state.selected = 'all'; render();", context);
assert.deepEqual(plain(rendered.layout.xaxis.range), ["2021-05-03", context.dateAfterWeek(siteData.weeks.at(-1))]);
assert.equal(rendered.traces[0].x[0], "2010-01-04");
assert.equal(rendered.traces[1].y[0], null);
assert.equal(rendered.traces[1].y[siteData.weeks.indexOf("2021-05-03")], siteData.series.all.slow[siteData.weeks.indexOf("2021-05-03")]);
assert.deepEqual(plain(rendered.layout.updatemenus[0].buttons), plain(context.rangeButtons(siteData)));
vm.runInContext("selectSeries('math.IT');", context);
assert.deepEqual(plain(rendered.layout.xaxis.range), plain(context.defaultRange(siteData)));
assert.deepEqual(plain(rendered.traces[0].y), plain(context.stepY(siteData.series['math.IT'].counts)));
console.log("extended chart render tests passed");

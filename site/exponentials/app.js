const state = {
  data: null,
  selected: "all",
};

const chart = document.getElementById("chart");
const select = document.getElementById("fieldSelect");
const latestWeek = document.getElementById("latestWeek");
const latestCount = document.getElementById("latestCount");
const slowDouble = document.getElementById("slowDouble");
const fastDouble = document.getElementById("fastDouble");
const fitNote = document.getElementById("fitNote");
const updatedAt = document.getElementById("updatedAt");

const colors = {
  blue: "#436f9c",
  blueSoft: "rgba(67, 111, 156, 0.92)",
  orange: "#f59e0b",
  black: "#111827",
  paper: "#f6f7f4",
  plot: "#fbfcfa",
  muted: "#66717f",
  grid: "#ffffff",
};

const MONTH_LETTERS = [
  "J",
  "F",
  "M",
  "A",
  "M",
  "J",
  "J",
  "A",
  "S",
  "O",
  "N",
  "D",
];
const DAY_MS = 24 * 60 * 60 * 1000;
let relayoutHandlerAttached = false;
let tickRelayoutInFlight = false;

function fmtInt(value) {
  return Number(value).toLocaleString("en-US");
}

function siteRootUrl() {
  const appScript = Array.from(document.scripts).find((script) =>
    script.src && new URL(script.src).pathname.endsWith("/app.js"),
  );
  if (!appScript) throw new Error("Could not determine the site root URL");
  return new URL("./", appScript.src);
}

function selectedFromPath(seriesById) {
  const rootPath = siteRootUrl().pathname;
  if (!window.location.pathname.startsWith(rootPath)) return "all";
  const relativePath = window.location.pathname
    .slice(rootPath.length)
    .replace(/\/+$/, "");
  if (!relativePath || relativePath.includes("/")) return "all";
  let seriesId;
  try {
    seriesId = decodeURIComponent(relativePath);
  } catch {
    return "all";
  }
  return Object.hasOwn(seriesById, seriesId) ? seriesId : "all";
}

function urlForSeries(seriesId) {
  const url = new URL(window.location.href);
  const rootUrl = siteRootUrl();
  url.pathname =
    seriesId === "all"
      ? rootUrl.pathname
      : `${rootUrl.pathname}${encodeURIComponent(seriesId)}`;
  return url;
}

function selectSeries(seriesId, updateHistory = false) {
  if (!Object.hasOwn(state.data.series, seriesId)) return;
  state.selected = seriesId;
  select.value = seriesId;
  if (updateHistory) {
    window.history.pushState({ seriesId }, "", urlForSeries(seriesId));
  }
  render();
}

function doublingText(years) {
  if (!Number.isFinite(years) || years <= 0) return "n/a";
  const months = years * 12;
  if (years >= 2) return `${Math.round(years)} yrs`;
  if (months >= 1.5) return `${Math.round(months)} months`;
  return `${months.toFixed(1)} months`;
}

function dateAfterWeek(iso) {
  const date = new Date(`${iso}T00:00:00Z`);
  date.setUTCDate(date.getUTCDate() + 7);
  return date.toISOString().slice(0, 10);
}

function isoDate(date) {
  return date.toISOString().slice(0, 10);
}

function utcDate(iso) {
  return new Date(`${String(iso).slice(0, 10)}T00:00:00Z`);
}

function axisDateIso(value) {
  if (typeof value === "number") return isoDate(new Date(value));
  const parsed = new Date(value);
  if (Number.isFinite(parsed.getTime())) return isoDate(parsed);
  return String(value).slice(0, 10);
}

function fullRange(weeks) {
  return [weeks[0], dateAfterWeek(weeks[weeks.length - 1])];
}

function defaultRange(payload) {
  const [start, end] = fullRange(payload.weeks);
  return [payload.default_view_start_date > start ? payload.default_view_start_date : start, end];
}

function trailingRange(weeks, years) {
  const [start, end] = fullRange(weeks);
  const cutoff = utcDate(end);
  // Calendar-year window anchored to the data, never to today's date or a prior zoom.
  const month = cutoff.getUTCMonth();
  cutoff.setUTCFullYear(cutoff.getUTCFullYear() - years);
  if (cutoff.getUTCMonth() !== month) cutoff.setUTCDate(0); // Leap-day clamp.
  return [isoDate(cutoff) > start ? isoDate(cutoff) : start, end];
}

function rangeButtons(payload) {
  const choices = [
    ["2021+", defaultRange(payload)],
    ...[1, 3, 5, 10].map((years) => [`${years}Y`, trailingRange(payload.weeks, years)]),
    ["All", fullRange(payload.weeks)],
  ];
  return choices.map(([label, range]) => ({
    label,
    method: "relayout",
    args: [{ "xaxis.range": range, "xaxis.autorange": false }],
  }));
}

function stepX(weeks) {
  return weeks.flatMap((week, index) => [week, dateAfterWeek(weeks[index])]);
}

function stepY(values) {
  return values.flatMap((value) => [value, value]);
}

function yearShapes(weeks) {
  const firstYear = Number(weeks[0].slice(0, 4));
  const lastYear = Number(weeks[weeks.length - 1].slice(0, 4));
  const shapes = [];
  for (let year = firstYear + 1; year <= lastYear; year += 1) {
    shapes.push({
      type: "line",
      xref: "x",
      yref: "paper",
      x0: `${year}-01-01`,
      x1: `${year}-01-01`,
      y0: 0,
      y1: 1,
      line: { color: "#ffffff", width: 1.5 },
      layer: "above",
    });
  }
  return shapes;
}

function monthTicks(start, end) {
  const ticks = [];
  const text = [];
  const cursor = new Date(
    Date.UTC(start.getUTCFullYear(), start.getUTCMonth(), 1),
  );
  if (cursor < start) cursor.setUTCMonth(cursor.getUTCMonth() + 1);

  while (cursor <= end) {
    ticks.push(isoDate(cursor));
    text.push(MONTH_LETTERS[cursor.getUTCMonth()]);
    cursor.setUTCMonth(cursor.getUTCMonth() + 1);
  }
  return { ticks, text };
}

function yearTicks(start, end) {
  const ticks = [];
  const text = [];
  for (
    let year = start.getUTCFullYear();
    year <= end.getUTCFullYear();
    year += 1
  ) {
    const yearStart = Date.UTC(year, 0, 1);
    const yearEnd = Date.UTC(year + 1, 0, 1);
    const visibleStart = Math.max(yearStart, start.getTime());
    const visibleEnd = Math.min(yearEnd, end.getTime());
    if (visibleStart >= visibleEnd) continue;
    ticks.push(isoDate(new Date((visibleStart + visibleEnd) / 2)));
    text.push(String(year));
  }
  return { ticks, text };
}

function plotWidth() {
  const rect = chart.getBoundingClientRect();
  return Math.max(220, rect.width - 105);
}

function adaptiveTicks(range) {
  const start = utcDate(range[0]);
  const end = utcDate(range[1]);
  const months = monthTicks(start, end);
  const visibleDays = Math.max(1, (end - start) / DAY_MS);
  const minMonthLabelWidth = visibleDays > 900 ? 30 : 24;
  const canFitMonthInitials =
    months.ticks.length * minMonthLabelWidth <= plotWidth();
  return canFitMonthInitials ? months : yearTicks(start, end);
}

function currentRange(weeks) {
  const axisRange = chart._fullLayout?.xaxis?.range;
  if (Array.isArray(axisRange) && axisRange.length === 2) {
    return [axisDateIso(axisRange[0]), axisDateIso(axisRange[1])];
  }
  return fullRange(weeks);
}

function axisTickLayout(weeks, range = currentRange(weeks)) {
  const { ticks, text } = adaptiveTicks(range);
  return {
    "xaxis.tickmode": "array",
    "xaxis.tickvals": ticks,
    "xaxis.ticktext": text,
  };
}

function refreshAxisTicks() {
  if (!state.data || tickRelayoutInFlight) return;
  tickRelayoutInFlight = true;
  Plotly.relayout(chart, axisTickLayout(state.data.weeks)).finally(() => {
    tickRelayoutInFlight = false;
  });
}

function attachRelayoutHandler() {
  if (relayoutHandlerAttached) return;
  relayoutHandlerAttached = true;
  chart.on("plotly_relayout", (event) => {
    if (tickRelayoutInFlight || !event) return;
    const xRangeChanged =
      event["xaxis.range"] ||
      event["xaxis.range[0]"] ||
      event["xaxis.range[1]"] ||
      event["xaxis.autorange"];
    if (xRangeChanged) {
      window.requestAnimationFrame(refreshAxisTicks);
    }
  });
  window.addEventListener("resize", () => {
    Plotly.Plots.resize(chart);
    window.requestAnimationFrame(refreshAxisTicks);
  });
}

function updateSummary(payload, series) {
  const latestIndex = series.counts.length - 1;
  const slowYears = series.components[0].doubling_time_years;
  const fastYears = series.components[1].doubling_time_years;
  latestWeek.textContent = payload.weeks[latestIndex];
  latestCount.textContent = fmtInt(series.counts[latestIndex]);
  slowDouble.textContent = doublingText(slowYears);
  fastDouble.textContent = doublingText(fastYears);
  const cutoff = payload.fit_end_date_exclusive ? ` to before ${payload.fit_end_date_exclusive} (complete weeks only; later counts are shown but not fitted)` : "";
  fitNote.textContent = `Fit from ${payload.fit_start_date || payload.start_date}${cutoff}: orange is the first slow exponential (${doublingText(slowYears)}); black adds an exponential fit to the residual (${doublingText(fastYears)}). Earlier counts are available with 10Y or All.`;
  updatedAt.textContent = `Updated ${payload.generated_at_utc.replace("T", " ").replace("+00:00", " UTC")}`;
}

function render() {
  const payload = state.data;
  const series = payload.series[state.selected];
  const weeks = payload.weeks;
  updateSummary(payload, series);
  const stepWeeks = stepX(weeks);
  const initialRange = defaultRange(payload);
  const { ticks, text } = adaptiveTicks(initialRange);

  const traces = [
    {
      name: `${series.label} papers`,
      type: "scatter",
      mode: "lines",
      x: stepWeeks,
      y: stepY(series.counts),
      fill: "tozeroy",
      line: { color: colors.blueSoft, width: 0, shape: "hv" },
      fillcolor: colors.blueSoft,
      hovertemplate: "%{x}<br><b>%{y:,}</b> papers<extra></extra>",
    },
    {
      name: "slow",
      type: "scatter",
      mode: "lines",
      x: weeks,
      y: series.slow,
      line: { color: colors.orange, width: 4, dash: "dash" },
      hovertemplate: "slow fit<br><b>%{y:.0f}</b><extra></extra>",
    },
    {
      name: "slow + residual",
      type: "scatter",
      mode: "lines",
      x: weeks,
      y: series.total_fit,
      line: { color: colors.black, width: 4 },
      hovertemplate: "total fit<br><b>%{y:.0f}</b><extra></extra>",
    },
  ];

  const layout = {
    autosize: true,
    paper_bgcolor: colors.paper,
    plot_bgcolor: colors.plot,
    margin: { l: 78, r: 22, t: 48, b: 118 },
    showlegend: false,
    hovermode: "x unified",
    dragmode: "zoom",
    font: {
      family: "Avenir Next, Segoe UI, Helvetica Neue, sans-serif",
      size: 16,
      color: colors.black,
    },
    xaxis: {
      tickmode: "array",
      tickvals: ticks,
      ticktext: text,
      showgrid: false,
      zeroline: false,
      showline: false,
      fixedrange: false,
      range: initialRange,
      tickfont: { size: 20 },
      rangeslider: {
        visible: true,
        thickness: 0.08,
        bgcolor: "#edf1f2",
        bordercolor: "#c8d0d7",
        borderwidth: 1,
      },
    },
    yaxis: {
      rangemode: "tozero",
      zeroline: false,
      showgrid: false,
      showline: true,
      linecolor: colors.black,
      linewidth: 1,
      ticks: "",
      tickfont: { size: 20 },
      automargin: true,
    },
    updatemenus: [{
      type: "buttons",
      direction: "right",
      x: 0,
      y: 1.08,
      xanchor: "left",
      yanchor: "bottom",
      bgcolor: "rgba(255, 255, 255, 0.84)",
      bordercolor: "#c8d0d7",
      borderwidth: 1,
      font: { size: 13, color: colors.black },
      showactive: false,
      buttons: rangeButtons(payload),
    }],
    shapes: yearShapes(weeks),
  };

  const config = {
    responsive: true,
    displaylogo: false,
    scrollZoom: true,
    modeBarButtonsToRemove: ["select2d", "lasso2d", "toggleSpikelines"],
  };

  Plotly.react(chart, traces, layout, config).then(() => {
    attachRelayoutHandler();
    refreshAxisTicks();
  });
}

async function init() {
  const response = await fetch("./data/series.json", { cache: "no-store" });
  state.data = await response.json();
  state.selected = selectedFromPath(state.data.series);
  const seriesOptions = Object.values(state.data.series).sort((a, b) => {
    if (a.id === "all") return -1;
    if (b.id === "all") return 1;
    return a.label.localeCompare(b.label);
  });
  for (const series of seriesOptions) {
    const option = document.createElement("option");
    option.value = series.id;
    option.textContent =
      series.id === "all" ? "All math" : `${series.label} (${series.id})`;
    select.append(option);
  }
  select.value = state.selected;
  select.addEventListener("change", () => {
    selectSeries(select.value, true);
  });
  window.addEventListener("popstate", () => {
    selectSeries(selectedFromPath(state.data.series));
  });
  render();
}

init().catch((error) => {
  document.body.innerHTML = `<pre>${error.stack || error}</pre>`;
});

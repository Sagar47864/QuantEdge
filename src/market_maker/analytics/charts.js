export const colors = {
  violet: "#5a42ba", blue: "#216a9b", green: "#18795f", red: "#ad463a",
  ink: "#272836", amber: "#96621e", gray: "#777181"
};

export function number(value) {
  if (!["number", "string"].includes(typeof value) || value === "") return null;
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

export function format(value, digits = 2) {
  const parsed = number(value);
  return parsed === null ? "—" : parsed.toLocaleString("en-US", { maximumFractionDigits: digits });
}

export function dollars(value, digits = 2) {
  const parsed = number(value);
  return parsed === null ? "—" : parsed.toLocaleString("en-US", {
    style: "currency", currency: "USD", maximumFractionDigits: digits
  });
}

function svg(tag, attributes = {}, label) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (label !== undefined) node.textContent = label;
  return node;
}

function frame(node, { title, xDomain, yDomain, xLabel, xFormat, yFormat, height }) {
  const width = Math.max(256, Math.floor(node.clientWidth) - 16);
  const left = 72, top = 12, right = width - 15, bottom = height - 38;
  const [xmin, xmax] = xDomain, [ymin, ymax] = yDomain;
  const chart = svg("svg", { viewBox: "0 0 " + width + " " + height, role: "img", "aria-label": title });
  const x = value => left + (value - xmin) / (xmax - xmin) * (right - left);
  const y = value => bottom - (value - ymin) / (ymax - ymin) * (bottom - top);
  for (let i = 0; i <= 4; i++) {
    const value = ymin + (ymax - ymin) * i / 4;
    chart.append(
      svg("line", { x1: left, x2: right, y1: y(value), y2: y(value), class: "grid" }),
      svg("text", { x: left - 7, y: y(value) + 4, "text-anchor": "end", class: "axis" }, yFormat(value))
    );
  }
  if (ymin < 0 && ymax > 0) {
    chart.append(svg("line", { x1: left, x2: right, y1: y(0), y2: y(0), class: "zero" }));
  }
  for (let i = 0; i <= 4; i++) {
    const value = xmin + (xmax - xmin) * i / 4;
    chart.append(svg("text", { x: x(value), y: bottom + 16, "text-anchor": "middle", class: "axis" }, xFormat(value)));
  }
  chart.append(svg("text", { x: (left + right) / 2, y: height - 4, "text-anchor": "middle", class: "axis" }, xLabel));
  node.append(chart);
  return { chart, x, y, left, right, top, bottom, width };
}

function domain(values, includeZero = false) {
  let min = includeZero ? 0 : values[0], max = min;
  for (const value of values) {
    min = Math.min(min, value);
    max = Math.max(max, value);
  }
  const padding = (max - min) * .07 || Math.max(Math.abs(min) * .005, .002);
  return [
    includeZero && min === 0 ? 0 : min - padding,
    includeZero && max === 0 && min < 0 ? 0 : max + padding
  ];
}

function legend(node, series) {
  const wrapper = document.createElement("div");
  wrapper.className = "legend";
  for (const item of series) {
    const label = document.createElement("span"), swatch = document.createElement("i");
    swatch.style.background = item.color;
    label.append(swatch, item.label);
    wrapper.append(label);
  }
  node.append(wrapper);
}

export function empty(node, message = "No observations are available for this chart.") {
  const p = document.createElement("p");
  p.className = "empty";
  p.textContent = message;
  node.replaceChildren(p);
}

function tooltip(node) {
  const tip = document.createElement("div");
  tip.className = "tooltip";
  tip.hidden = true;
  node.append(tip);
  return {
    show(event, value) {
      const rect = node.getBoundingClientRect();
      tip.textContent = value;
      tip.hidden = false;
      tip.style.left = Math.max(3, Math.min(rect.width - tip.offsetWidth - 3, event.clientX - rect.left + 11)) + "px";
      tip.style.top = Math.max(0, event.clientY - rect.top - tip.offsetHeight - 9) + "px";
    },
    hide() { tip.hidden = true; }
  };
}

export function lines(node, rows, series, options) {
  node.replaceChildren();
  const points = rows.filter(row => number(row.elapsed_ms) !== null);
  const data = series.map(item => ({
    ...item, values: points.map(row => {
      const value = number(row[item.key]);
      return value === null ? null : value * (item.scale ?? 1);
    })
  })).filter(item => item.values.some(value => value !== null));
  if (!points.length || !data.length) return empty(node);
  const times = points.map(row => number(row.elapsed_ms));
  const min = times[0], max = Math.max(min + 1, times.at(-1));
  const markers = (options.fills ?? []).filter(fill =>
    number(fill.price) !== null && number(fill.elapsed_ms) !== null && fill.elapsed_ms >= min && fill.elapsed_ms <= max
  );
  const values = data.flatMap(item => item.values.filter(value => value !== null)).concat(markers.map(fill => number(fill.price)));
  const { chart, x, y, top, bottom, width, left, right } = frame(node, {
    title: options.title, xDomain: [min, max], yDomain: domain(values, options.zero),
    xLabel: "Elapsed time (ms)", xFormat: format, yFormat: options.format ?? format, height: options.height ?? 235
  });
  for (const item of data) {
    let path = "", previous = null;
    item.values.forEach((value, index) => {
      const elapsed = times[index];
      if (value !== null) {
        const px = x(elapsed).toFixed(2), py = y(value).toFixed(2);
        if (previous === null) {
          path += "M" + px + "," + py;
          if (item.values[index + 1] == null) {
            chart.append(svg("circle", { cx: px, cy: py, r: 2, fill: item.color }));
          }
        } else {
          path += (item.step ? "H" + px + "V" + py : "L" + px + "," + py);
        }
      }
      previous = value;
    });
    chart.append(svg("path", { d: path, class: "plot-line", stroke: item.color, "stroke-dasharray": item.dash ?? "none" }));
  }
  for (const fill of markers) {
    const px = x(fill.elapsed_ms), py = y(fill.price), dir = fill.side === "buy" ? 1 : -1;
    const polygon = svg("polygon", {
      points: [px + "," + (py - dir * 5), (px - 4) + "," + (py + dir * 4), (px + 4) + "," + (py + dir * 4)].join(" "),
      fill: dir === 1 ? colors.green : colors.red, stroke: "#fffefa", "stroke-width": ".7"
    });
    polygon.append(svg("title", {}, fill.side + " · " + format(fill.quantity, 4) + " @ " + dollars(fill.price, 4)));
    chart.append(polygon);
  }
  legend(node, markers.length ? [...data, {label: "▲ Buy", color: colors.green}, {label: "▼ Sell", color: colors.red}] : data);
  const cursor = svg("line", { class: "cursor", y1: top, y2: bottom, visibility: "hidden" });
  chart.append(cursor);
  const tip = tooltip(node);
  chart.addEventListener("pointermove", event => {
    const rect = chart.getBoundingClientRect();
    const position = (event.clientX - rect.left) * width / rect.width;
    if (position < left || position > right) {
      cursor.setAttribute("visibility", "hidden");
      tip.hide();
      return;
    }
    const time = min + (position - left) / (right - left) * (max - min);
    let index = 0;
    for (let i = 1; i < points.length; i++) {
      if (Math.abs(times[i] - time) < Math.abs(times[index] - time)) index = i;
    }
    cursor.setAttribute("x1", x(times[index]));
    cursor.setAttribute("x2", x(times[index]));
    cursor.setAttribute("visibility", "visible");
    const label = points[index].terminal_settlement ? "Terminal settlement" : "Event " + (points[index].event_index ?? index);
    const details = data.filter(item => item.values[index] !== null).map(item =>
      item.label + "  " + (options.format ?? format)(item.values[index])
    );
    tip.show(event, [label + " · " + format(times[index], 4) + " ms", ...details].join("\n"));
  });
  chart.addEventListener("pointerleave", () => {
    cursor.setAttribute("visibility", "hidden");
    tip.hide();
  });
}

export function scatter(node, fills) {
  node.replaceChildren();
  const points = fills.filter(item => item.capture !== null && item.markout !== null);
  if (!points.length) return empty(node, "No fills in this selection have a matured markout and capture value.");
  const { chart, x, y, top, bottom } = frame(node, {
    title: "Fill scatter plot, USD capture per unit versus signed markout in basis points",
    xDomain: domain(points.map(item => item.capture), true),
    yDomain: domain(points.map(item => item.markout), true),
    xLabel: "Spread capture / unit (USD)", xFormat: v => dollars(v, 4), yFormat: v => format(v, 1) + " bp",
    height: 218
  });
  chart.append(svg("line", { x1: x(0), x2: x(0), y1: top, y2: bottom, class: "zero" }));
  const tip = tooltip(node);
  for (const item of points) {
    const point = svg("circle", {
      cx: x(item.capture), cy: y(item.markout), r: 5, fill: item.side === "buy" ? colors.green : colors.red,
      "fill-opacity": ".80", stroke: "#fffefa", "stroke-width": ".75"
    });
    const label = item.execution_id + " · " + item.side + "\nCapture " + dollars(item.capture, 5) + " / unit\nMarkout " + format(item.markout, 3) + " bps";
    point.append(svg("title", {}, label));
    point.addEventListener("pointermove", event => tip.show(event, label));
    point.addEventListener("pointerleave", tip.hide);
    chart.append(point);
  }
  legend(node, [{label: "Buy", color: colors.green}, {label: "Sell", color: colors.red}]);
}

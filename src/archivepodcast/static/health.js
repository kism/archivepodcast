/**
 * Health monitoring module for checking system status
 */

// Initialize health check on page load
document.addEventListener("DOMContentLoaded", () => {
  fetchHealth();
  fetchProfile();
});

/**
 * Fetches health status from API endpoint
 */
export function fetchHealth() {
  fetch("/api/health")
    .then((response) => {
      return response.json();
    })
    .then((data) => {
      console.log("Health data received");
      populateHealth(data);
      populateRssViewer(Object.keys(data.podcasts ?? {}));
    })
    .catch((error) => console.error("Error fetching health data:", error));
}

export function fetchProfile() {
  fetch("/api/profile")
    .then((response) => {
      return response.json();
    })
    .then((data) => {
      console.log("Profile data received");
      populateProfile(data);
    })
    .catch((error) => console.error("Error fetching profile data:", error));
}

/**
 * Turns the flat {"a/b": seconds} map from /api/profile into an indented tree,
 * the same shape get_event_times_str() logs on the python side.
 * @param {Object<string, number>} times
 * @returns {string}
 */
function renderTimes(times) {
  const root = { duration: null, children: {} };
  for (const [path, duration] of Object.entries(times ?? {})) {
    let node = root;
    if (path !== "root") {
      for (const part of path.split("/")) {
        node.children[part] ??= { duration: null, children: {} };
        node = node.children[part];
      }
    }
    node.duration = duration;
  }

  const lines = [];
  const render = (name, node, indent) => {
    const duration = node.duration === null ? "No duration" : `${node.duration.toFixed(2)}s`;
    lines.push(`${" ".repeat(indent)}${name}: ${duration}`);
    for (const [childName, child] of Object.entries(node.children)) {
      render(childName, child, indent + 2);
    }
  };
  render("root", root, 0);

  return lines.join("\n");
}

export function populateProfile(data) {
  const profileDiv = document.getElementById("profile");
  profileDiv.innerHTML = "";

  const description = document.createElement("h2");
  description.textContent = `Timer stats per: /api/profile`;
  profileDiv.appendChild(description);

  const timerDisplay = document.createElement("div");
  timerDisplay.classList.add("health-table");
  timerDisplay.style.whiteSpace = "pre";
  timerDisplay.textContent = renderTimes(data.times);
  profileDiv.appendChild(timerDisplay);
}

/**
 * Renders health status data in the UI
 * @param {Object} data - Health status data
 */
export function populateHealth(data) {
  const healthDiv = document.getElementById("health");
  healthDiv.innerHTML = "";

  const description = document.createElement("h2");
  description.textContent = `Health per: /api/health`;
  healthDiv.appendChild(description);

  for (const [section, sectionData] of Object.entries(data)) {
    const sectionContainer = document.createElement("p");
    sectionContainer.classList.add("health-table");
    const sectionTitle = document.createElement("h3");
    sectionTitle.textContent = section;
    sectionContainer.appendChild(sectionTitle);

    if (typeof sectionData === "object" && sectionData !== null) {
      const table = generateTable(sectionData);
      sectionContainer.appendChild(table);
    } else {
      const table = document.createElement("table");
      const row = document.createElement("tr");
      const cell = document.createElement("td");

      cell.textContent = sectionData;
      row.appendChild(cell);
      table.appendChild(row);
      sectionContainer.appendChild(table);
    }
    healthDiv.appendChild(sectionContainer);
  }
}

/**
 * Generates an HTML table from health data
 * @param {Object} data - Health data to display
 * @returns {HTMLTableElement}
 */
function generateTable(data) {
  const table = document.createElement("table");
  for (const [key, value] of Object.entries(data)) {
    const row = document.createElement("tr");
    const cellKey = document.createElement("td");

    if (typeof value === "object" && value !== null) {
      cellKey.textContent = key;
    } else {
      cellKey.textContent = `${key}:`;
    }
    row.appendChild(cellKey);

    const cellValue = document.createElement("td");
    if (
      typeof value === "number" &&
      (key.toLowerCase().includes("date") || key.toLowerCase().includes("last") || key.toLowerCase().includes("time"))
    ) {
      const date = new Date(value * 1000);
      cellValue.textContent = `${date.toLocaleDateString()} ${date.toLocaleTimeString()}`;
    } else if (typeof value === "object" && value !== null) {
      cellValue.appendChild(generateTable(value));
    } else {
      cellValue.textContent = value;
      if (key.toLowerCase().includes("alive") || key.toLowerCase().includes("healthy")) {
        if (value === true) {
          cellValue.style.color = "green";
        } else if (value === false) {
          cellValue.style.color = "red";
        }
      }
    }
    row.appendChild(cellValue);

    table.appendChild(row);
  }
  return table;
}

/**
 * Renders a podcast picker that shows the formatted RSS XML of the selected feed
 * @param {string[]} names - podcast name_one_word values, same as /rss/<name>
 */
export function populateRssViewer(names) {
  const viewerDiv = document.getElementById("rss_viewer");
  viewerDiv.innerHTML = "";

  const description = document.createElement("h2");
  description.textContent = "RSS feed per: /rss/<name>";
  viewerDiv.appendChild(description);

  const select = document.createElement("select");
  for (const [label, value] of [["Select a podcast", ""], ...names.map((name) => [name, name])]) {
    const option = document.createElement("option");
    option.textContent = label;
    option.value = value;
    select.appendChild(option);
  }
  const selectWrapper = document.createElement("div");
  selectWrapper.classList.add("custom-select");
  selectWrapper.appendChild(select);
  viewerDiv.appendChild(selectWrapper);

  const pre = document.createElement("pre");
  pre.classList.add("health-table");
  pre.style.overflowX = "auto";
  viewerDiv.appendChild(pre);

  select.addEventListener("change", () => {
    pre.textContent = "";
    if (!select.value) return;
    fetch(`/rss/${encodeURIComponent(select.value)}`)
      .then((response) => response.text())
      .then((text) => {
        pre.replaceChildren(highlightXml(formatXml(text)));
      })
      .catch((error) => console.error("Error fetching rss:", error));
  });
}

const escapeAttr = (value) => value.replaceAll("&", "&amp;").replaceAll('"', "&quot;").replaceAll("<", "&lt;");

/**
 * Pretty-prints XML with 2-space indents, returns the input unchanged if it doesn't parse
 * @param {string} xmlText
 * @returns {string}
 */
export function formatXml(xmlText) {
  const doc = new DOMParser().parseFromString(xmlText, "application/xml");
  if (doc.getElementsByTagName("parsererror").length > 0) return xmlText;

  const serializer = new XMLSerializer();
  const lines = ['<?xml version="1.0" encoding="UTF-8"?>'];
  const walk = (node, depth) => {
    const pad = "  ".repeat(depth);
    if (node.nodeType !== Node.ELEMENT_NODE) {
      const text = serializer.serializeToString(node).trim();
      if (text) lines.push(pad + text);
      return;
    }
    const attrs = [...node.attributes].map((a) => ` ${a.name}="${escapeAttr(a.value)}"`).join("");
    if (node.children.length === 0) {
      const inner = [...node.childNodes].map((child) => serializer.serializeToString(child)).join("");
      lines.push(
        inner ? `${pad}<${node.tagName}${attrs}>${inner}</${node.tagName}>` : `${pad}<${node.tagName}${attrs}/>`,
      );
      return;
    }
    lines.push(`${pad}<${node.tagName}${attrs}>`);
    for (const child of node.childNodes) walk(child, depth + 1);
    lines.push(`${pad}</${node.tagName}>`);
  };
  walk(doc.documentElement, 0);
  return lines.join("\n");
}

// Comments/CDATA, or a whole tag (quote-aware so ">" inside attribute values doesn't end it)
const XML_TOKEN = /(<!--[\s\S]*?-->|<!\[CDATA\[[\s\S]*?\]\]>)|(<[^>"]*(?:"[^"]*"[^>"]*)*>)/g;
// Inside a tag: the "<name" / "</name" / "<?name" opener, attribute names, quoted values
const TAG_PART = /^<[?/]?[\w:.-]+|[\w:.-]+(?==)|"[^"]*"/g;

/**
 * Syntax-highlights XML text as spans with xml-* classes. Builds nodes with textContent only, never innerHTML,
 * since feed content is untrusted.
 * ponytail: regex tokenizer, not a parser; fine for formatXml output, swap for a DOM walk if colours go wrong
 * @param {string} xmlText
 * @returns {DocumentFragment}
 */
export function highlightXml(xmlText) {
  const fragment = document.createDocumentFragment();
  const add = (text, className) => {
    if (!text) return;
    if (!className) {
      fragment.append(text);
      return;
    }
    const span = document.createElement("span");
    span.className = className;
    span.textContent = text;
    fragment.append(span);
  };
  const addTag = (tag) => {
    let last = 0;
    for (const match of tag.matchAll(TAG_PART)) {
      add(tag.slice(last, match.index), "xml-tag");
      const part = match[0];
      add(part, part[0] === "<" ? "xml-tag" : part[0] === '"' ? "xml-value" : "xml-attr");
      last = match.index + part.length;
    }
    add(tag.slice(last), "xml-tag");
  };

  let last = 0;
  for (const match of xmlText.matchAll(XML_TOKEN)) {
    add(xmlText.slice(last, match.index));
    if (match[1]) add(match[1], "xml-comment");
    else addTag(match[2]);
    last = match.index + match[0].length;
  }
  add(xmlText.slice(last));
  return fragment;
}

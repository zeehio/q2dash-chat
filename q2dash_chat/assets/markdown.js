(function () {
  "use strict";

  function escapeHtml(value) {
    return String(value === undefined || value === null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function unescapeHtml(value) {
    return String(value || "")
      .replace(/&lt;/g, "<")
      .replace(/&gt;/g, ">")
      .replace(/&quot;/g, '"')
      .replace(/&#39;/g, "'")
      .replace(/&amp;/g, "&");
  }

  function safeUrl(raw) {
    var url = String(raw || "").trim().replace(/^<|>$/g, "");
    if (!url) return null;
    if (/^(https?:\/\/|mailto:)/i.test(url)) return url;
    if (/^(\/(?!\/)|#)/.test(url)) return url;
    return null;
  }

  // Render inline Markdown after escaping all raw HTML first, so message
  // content can never inject markup or scripts.
  function renderInline(text) {
    var tokens = [];
    function token(html) {
      tokens.push(html);
      return "\uE000" + (tokens.length - 1) + "\uE001";
    }

    var html = escapeHtml(text);
    html = html.replace(/`([^`\n]+)`/g, function (_match, code) {
      return token("<code>" + code + "</code>");
    });
    html = html.replace(/\[([^\]\n]+)\]\(([^)\s]+)(?:\s+&quot;[^&]*&quot;)?\)/g, function (_match, label, url) {
      var href = safeUrl(unescapeHtml(url));
      var labelHtml = renderInline(unescapeHtml(label));
      if (!href) return token(labelHtml);
      return token(
        '<a href="' + escapeHtml(href) + '" target="_blank" rel="noopener noreferrer">' + labelHtml + "</a>"
      );
    });
    html = html.replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>");
    html = html.replace(/__([^_\n]+)__/g, "<strong>$1</strong>");
    html = html.replace(/~~([^~\n]+)~~/g, "<del>$1</del>");
    html = html.replace(/(^|[^\w*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
    html = html.replace(/(^|[^\w_])_([^_\n]+)_(?!\w)/g, "$1<em>$2</em>");
    html = html.replace(/\n/g, "<br>");
    var guard = 0;
    while (/\uE000\d+\uE001/.test(html) && guard < 20) {
      html = html.replace(/\uE000(\d+)\uE001/g, function (_match, index) {
        var value = tokens[Number(index)];
        return value === undefined ? "" : value;
      });
      guard += 1;
    }
    return html;
  }

  function splitTableRow(line) {
    var trimmed = String(line || "").trim();
    if (trimmed.charAt(0) === "|") trimmed = trimmed.slice(1);
    if (trimmed.charAt(trimmed.length - 1) === "|" && trimmed.charAt(trimmed.length - 2) !== "\\") {
      trimmed = trimmed.slice(0, -1);
    }
    var cells = [];
    var cell = "";
    for (var index = 0; index < trimmed.length; index += 1) {
      var ch = trimmed.charAt(index);
      if (ch === "|" && (index === 0 || trimmed.charAt(index - 1) !== "\\")) {
        cells.push(cell.trim());
        cell = "";
      } else {
        cell = cell + ch;
      }
    }
    cells.push(cell.trim());
    return cells;
  }

  function isTableSeparator(line) {
    var trimmed = String(line || "").trim();
    if (!trimmed || trimmed.indexOf("-") < 0) return false;
    var cells = splitTableRow(trimmed);
    if (!cells.length) return false;
    return cells.every(function (cell) { return /^:?-{3,}:?$/.test(cell); });
  }

  function isTableStart(lines, index) {
    if (index + 1 >= lines.length) return false;
    if (String(lines[index] || "").indexOf("|") < 0) return false;
    return isTableSeparator(lines[index + 1]);
  }

  function isBlockStart(line) {
    return (
      /^\s{0,3}(```|~~~)/.test(line) ||
      /^\s{0,3}#{1,6}\s+/.test(line) ||
      /^\s{0,3}([-*+]|\d+[.)])\s+/.test(line) ||
      /^\s{0,3}>\s?/.test(line) ||
      /^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(line)
    );
  }

  function renderTable(lines, start) {
    var header = splitTableRow(lines[start]);
    var aligns = splitTableRow(lines[start + 1]).map(function (cell) {
      var left = cell.charAt(0) === ":";
      var right = cell.charAt(cell.length - 1) === ":";
      if (left && right) return "center";
      if (right) return "right";
      return "left";
    });
    ensureColumns(header, aligns.length);
    var html = "<table><thead><tr>";
    for (var index = 0; index < header.length; index += 1) {
      html += '<th style="text-align:' + (aligns[index] || "left") + '">' + renderInline(header[index]) + "</th>";
    }
    html += "</tr></thead><tbody>";
    var cursor = start + 2;
    while (cursor < lines.length) {
      var line = lines[cursor];
      if (!String(line || "").trim() || String(line).indexOf("|") < 0) break;
      var cells = splitTableRow(line);
      ensureColumns(cells, header.length);
      html += "<tr>";
      for (var cellIndex = 0; cellIndex < header.length; cellIndex += 1) {
        html += '<td style="text-align:' + (aligns[cellIndex] || "left") + '">' + renderInline(cells[cellIndex] || "") + "</td>";
      }
      html += "</tr>";
      cursor += 1;
    }
    html += "</tbody></table>";
    return { html: html, next: cursor };
  }

  function ensureColumns(cells, count) {
    while (cells.length < count) cells.push("");
  }

  function renderBlocks(lines) {
    var html = "";
    var index = 0;
    while (index < lines.length) {
      var line = lines[index];
      var trimmed = String(line || "").trim();
      if (!trimmed) {
        index += 1;
        continue;
      }

      var fence = /^\s{0,3}(`{3,}|~{3,})\s*([A-Za-z0-9_+.-]*)\s*$/.exec(line);
      if (fence) {
        var marker = fence[1];
        var fenceChar = marker.charAt(0);
        var fenceLength = marker.length;
        var closeRe = new RegExp("^\\s{0,3}" + fenceChar + "{" + fenceLength + ",}\\s*$");
        var language = fence[2] || "";
        var codeLines = [];
        index += 1;
        while (index < lines.length && !closeRe.test(lines[index])) {
          codeLines.push(lines[index]);
          index += 1;
        }
        if (index < lines.length) index += 1;
        var cls = language ? ' class="language-' + escapeHtml(language) + '"' : "";
        html += "<pre><code" + cls + ">" + escapeHtml(codeLines.join("\n")) + "</code></pre>";
        continue;
      }

      var heading = /^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$/.exec(line);
      if (heading) {
        var level = Math.min(heading[1].length, 4);
        html += "<h" + level + ">" + renderInline(heading[2]) + "</h" + level + ">";
        index += 1;
        continue;
      }

      if (/^\s{0,3}([-*_])(?:\s*\1){2,}\s*$/.test(line)) {
        html += "<hr>";
        index += 1;
        continue;
      }

      if (/^\s{0,3}>\s?/.test(line)) {
        var quoteLines = [];
        while (index < lines.length && /^\s{0,3}>\s?/.test(lines[index])) {
          quoteLines.push(lines[index].replace(/^\s{0,3}>\s?/, ""));
          index += 1;
        }
        html += "<blockquote>" + renderBlocks(quoteLines) + "</blockquote>";
        continue;
      }

      if (isTableStart(lines, index)) {
        var table = renderTable(lines, index);
        html += table.html;
        index = table.next;
        continue;
      }

      var unordered = /^\s{0,3}[-*+]\s+(.*)$/.exec(line);
      var ordered = /^\s{0,3}\d+[.)]\s+(.*)$/.exec(line);
      if (unordered || ordered) {
        var isOrdered = Boolean(ordered && !unordered);
        var itemRe = isOrdered ? /^\s{0,3}\d+[.)]\s+(.*)$/ : /^\s{0,3}[-*+]\s+(.*)$/;
        var items = [];
        while (index < lines.length) {
          var item = itemRe.exec(lines[index]);
          if (item) {
            items.push(item[1]);
            index += 1;
          } else if (items.length && /^\s{2,}\S/.test(lines[index])) {
            items[items.length - 1] += "\n" + lines[index].trim();
            index += 1;
          } else {
            break;
          }
        }
        var tag = isOrdered ? "ol" : "ul";
        html += "<" + tag + ">";
        items.forEach(function (entry) {
          html += "<li>" + renderInline(entry) + "</li>";
        });
        html += "</" + tag + ">";
        continue;
      }

      var paragraphLines = [line];
      index += 1;
      while (index < lines.length) {
        var nextLine = lines[index];
        if (!String(nextLine || "").trim()) break;
        if (isBlockStart(nextLine) || isTableStart(lines, index)) break;
        paragraphLines.push(nextLine);
        index += 1;
      }
      html += "<p>" + renderInline(paragraphLines.join("\n")) + "</p>";
    }
    return html;
  }

  function renderMarkdown(text) {
    var normalized = String(text === undefined || text === null ? "" : text)
      .replace(/\r\n?/g, "\n")
      .replace(/\t/g, "    ");
    return renderBlocks(normalized.split("\n"));
  }

  var root = typeof window !== "undefined" ? window : globalThis;
  root.Q2DashMarkdown = { render: renderMarkdown, renderInline: renderInline };
})();

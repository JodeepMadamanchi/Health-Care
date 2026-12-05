/** Dynamic SVG runway chart rendered directly from live SQLite stockout telemetry. */

export function renderRunwayChart(container, stockouts, criticalDays = 7, warningDays = 14) {
  const items = stockouts
    .filter((s) => s.days_to_stockout !== null)
    .slice(0, 10);

  if (!items.length) {
    container.innerHTML = `<p class="muted-note">No active consumption telemetry available.</p>`;
    return;
  }

  const maxDays = Math.max(30, ...items.map((i) => Math.min(45, i.days_to_stockout)));
  const rowH = 30;
  const height = items.length * rowH + 28;
  const labelW = 195;
  const barAreaW = 280;
  const totalW = labelW + barAreaW + 70;

  const thresholdX = labelW + (Math.min(criticalDays, maxDays) / maxDays) * barAreaW;
  const warningX = labelW + (Math.min(warningDays, maxDays) / maxDays) * barAreaW;

  const rowsSvg = items
    .map((item, idx) => {
      const y = idx * rowH + 14;
      const capped = Math.min(item.days_to_stockout, maxDays);
      const w = Math.max(4, (capped / maxDays) * barAreaW);
      const color =
        item.severity === "CRITICAL"
          ? "#ef4444"
          : item.severity === "WARNING"
          ? "#f59e0b"
          : "#10b981";
      const label = `${item.facility_code} · ${item.medicine_name}`;
      return `
        <g transform="translate(0, ${y})">
          <text x="0" y="13" fill="#cbd5e1" font-size="11.5" font-family="Inter, sans-serif">${escapeXml(label)}</text>
          <rect x="${labelW}" y="3" width="${barAreaW}" height="12" rx="6" fill="#0b1120" />
          <rect x="${labelW}" y="3" width="${w.toFixed(1)}" height="12" rx="6" fill="${color}" />
          <text x="${labelW + barAreaW + 10}" y="13" fill="#f1f5f9" font-size="11.5" font-weight="700" font-family="JetBrains Mono, monospace">${item.days_to_stockout}d</text>
        </g>
      `;
    })
    .join("");

  container.innerHTML = `
    <svg viewBox="0 0 ${totalW} ${height}" style="width:100%; height:auto;" role="img" aria-label="Stock runway chart">
      <line x1="${thresholdX}" y1="6" x2="${thresholdX}" y2="${height - 14}" stroke="#ef4444" stroke-dasharray="3,3" stroke-opacity="0.7" />
      <line x1="${warningX}" y1="6" x2="${warningX}" y2="${height - 14}" stroke="#f59e0b" stroke-dasharray="3,3" stroke-opacity="0.6" />
      ${rowsSvg}
      <text x="${thresholdX}" y="${height - 2}" fill="#fca5a5" font-size="10" text-anchor="middle">Critical (${criticalDays}d)</text>
      <text x="${warningX}" y="${height - 2}" fill="#fcd34d" font-size="10" text-anchor="middle">Warn (${warningDays}d)</text>
    </svg>
  `;
}

function escapeXml(str) {
  return String(str).replace(/[<>&'"]/g, (ch) => {
    const map = { "<": "&lt;", ">": "&gt;", "&": "&amp;", "'": "&apos;", '"': "&quot;" };
    return map[ch];
  });
}

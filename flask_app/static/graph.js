/* Graphe organisations -> domaines principaux (SVG), données dans #gdata */
(function () {
  var box = document.getElementById("graph"), raw = document.getElementById("gdata");
  if (!box || !raw) return;
  var G = JSON.parse(raw.textContent), orgs = G.orgs, doms = G.doms, edges = G.edges;
  var esc = function (s) { return String(s).replace(/[&<>"']/g, function (c) { return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]; }); };
  if (!orgs.length || !doms.length) { box.innerHTML = '<div class="empty">Pas assez de données pour tracer le graphe.</div>'; return; }

  var W = 900, rowH = 34, H = Math.max(orgs.length, doms.length) * rowH + 30, xl = 250, xr = W - 250, bw = 230;
  var yl = function (i) { return orgs.length === 1 ? H / 2 : 20 + i * (H - 40) / (orgs.length - 1); };
  var yr = function (j) { return doms.length === 1 ? H / 2 : 20 + j * (H - 40) / (doms.length - 1); };
  var emax = Math.max.apply(null, edges.map(function (e) { return e.n; }).concat([1]));

  var paths = edges.map(function (e) {
    var y1 = yl(e.i), y2 = yr(e.j), mx = (xl + xr) / 2;
    return '<path class="edge" data-o="' + e.i + '" data-d="' + e.j + '" d="M' + xl + ' ' + y1 + ' C' + mx + ' ' + y1 + ' ' + mx + ' ' + y2 + ' ' + xr + ' ' + y2 +
      '" stroke-width="' + (1.5 + 6.5 * e.n / emax).toFixed(1) + '" opacity=".35"><title>' + esc(e.o) + ' → ' + esc(e.d) + ' : ' + e.n + ' rapport' + (e.n > 1 ? "s" : "") + '</title></path>';
  }).join("");
  var left = orgs.map(function (o, i) {
    var l = o.label.length > 30 ? o.label.slice(0, 29) + "…" : o.label;
    return '<g class="nd" data-side="o" data-i="' + i + '" tabindex="0"><rect x="' + (xl - bw) + '" y="' + (yl(i) - 13) + '" width="' + bw + '" height="26" rx="5"/>' +
      '<text x="' + (xl - bw + 10) + '" y="' + (yl(i) + 4.5) + '">' + esc(l) + '</text><text class="sub" x="' + (xl - 10) + '" y="' + (yl(i) + 4.5) + '" text-anchor="end">' + o.n + '</text><title>' + esc(o.label) + '</title></g>';
  }).join("");
  var right = doms.map(function (d, j) {
    return '<g class="nd" data-side="d" data-i="' + j + '" tabindex="0"><rect x="' + xr + '" y="' + (yr(j) - 13) + '" width="' + bw + '" height="26" rx="5"/>' +
      '<text x="' + (xr + 10) + '" y="' + (yr(j) + 4.5) + '">' + esc(d.label) + '</text><text class="sub" x="' + (xr + bw - 10) + '" y="' + (yr(j) + 4.5) + '" text-anchor="end">' + d.n + '</text></g>';
  }).join("");
  box.innerHTML = '<svg viewBox="0 0 ' + W + ' ' + H + '" width="' + W + '" role="img" aria-label="Liens entre organisations d\'accueil et domaines principaux">' + paths + left + right + '</svg>';

  function focus(side, i) {
    box.querySelectorAll(".edge").forEach(function (p) {
      var hit = i === null || p.dataset[side] === String(i);
      p.setAttribute("opacity", i === null ? ".35" : hit ? ".9" : ".06");
    });
    box.querySelectorAll(".nd").forEach(function (g) {
      g.classList.toggle("act", i !== null && g.dataset.side === side && g.dataset.i === String(i));
    });
  }
  box.addEventListener("mouseover", function (e) { var g = e.target.closest(".nd"); focus(g ? g.dataset.side : "o", g ? +g.dataset.i : null); });
  box.addEventListener("mouseleave", function () { focus("o", null); });
  box.addEventListener("click", function (e) { var g = e.target.closest(".nd"); if (g) focus(g.dataset.side, +g.dataset.i); });
  box.addEventListener("focusin", function (e) { var g = e.target.closest(".nd"); if (g) focus(g.dataset.side, +g.dataset.i); });
})();

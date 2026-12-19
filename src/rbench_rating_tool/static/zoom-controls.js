/**
 * Page zoom for the pages' own "-" / "+" buttons (window.PageZoom.in/out),
 * doing what the browser's Cmd/Ctrl + and Cmd/Ctrl - shortcuts do.
 *
 * Real browser zoom cannot be driven from JavaScript, so this emulates it with
 * the CSS `zoom` property on <html>: the page's base zoom times a user factor
 * stepped through the zoom ladder desktop browsers use. The factor is kept in
 * localStorage (per page) so it survives reloads. After every change a
 * synthetic window `resize` is dispatched so pages that size panels from the
 * viewport (the rater view) refit themselves.
 *
 * Adapted from narRaters' static/zoom-controls.js (its floating magnifier
 * buttons removed). Partly AI-generated.
 */
(function () {
    'use strict';

    // Chrome's zoom levels, used as multipliers on the page's own base zoom;
    // 1 = the page's normal size.
    var LEVELS = [0.33, 0.5, 0.67, 0.75, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3];

    var storageKey = 'narraters-zoom:' + (location.pathname.split('/')[1] || 'dashboard');
    var baseZoom = 1;
    var factor = 1;

    function loadFactor() {
        try {
            var v = parseFloat(localStorage.getItem(storageKey));
            if (isFinite(v) && v >= LEVELS[0] && v <= LEVELS[LEVELS.length - 1]) return v;
        } catch (e) {}
        return 1;
    }

    function saveFactor() {
        try {
            if (factor === 1) localStorage.removeItem(storageKey);
            else localStorage.setItem(storageKey, String(factor));
        } catch (e) {}
    }

    // The page's stylesheet zoom, measured with the inline override cleared.
    // An in-flow probe is used instead of reading the computed `zoom` value
    // because ancestor zoom reliably scales in-flow boxes in every browser,
    // while computed-style support for `zoom` varies.
    function measureBaseZoom() {
        var inline = document.documentElement.style.zoom;
        document.documentElement.style.zoom = '';
        var probe = document.createElement('div');
        probe.style.cssText = 'position:absolute;left:-99999px;top:0;width:1000px;height:10px;' +
            'margin:0;padding:0;border:0;visibility:hidden;pointer-events:none;';
        document.body.appendChild(probe);
        var z = probe.getBoundingClientRect().width / 1000;
        probe.remove();
        document.documentElement.style.zoom = inline;
        return (isFinite(z) && z > 0) ? z : 1;
    }

    function applyZoom() {
        document.documentElement.style.zoom = factor === 1 ? '' : String(baseZoom * factor);
        // Let viewport-sized layouts refit.
        window.dispatchEvent(new Event('resize'));
    }

    function step(direction) {
        // Snap to the nearest ladder entry, then move one level.
        var idx = 0, best = Infinity;
        for (var i = 0; i < LEVELS.length; i++) {
            var d = Math.abs(LEVELS[i] - factor);
            if (d < best) { best = d; idx = i; }
        }
        idx = Math.max(0, Math.min(LEVELS.length - 1, idx + direction));
        factor = LEVELS[idx];
        saveFactor();
        applyZoom();
    }

    function init() {
        baseZoom = measureBaseZoom();
        factor = loadFactor();
        window.PageZoom = { in: function () { step(1); }, out: function () { step(-1); } };
        if (factor !== 1) applyZoom();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();

/**
 * Stand-in for the rbench server on the static demo page: answers the rater
 * view's fetch() calls from window.DEMO_PAYLOAD (first pass) and keeps the
 * ratings in localStorage. AI-generated.
 */
(function () {
    'use strict';

    var STORAGE_KEY = 'rbench-demo-pass-1';
    // set by Reset so the page's save-on-close can't write the ratings back
    var resetting = false;

    // A saved segment (save-payload shape) back into the rated_texts shape the
    // page loads; the recall text always comes from the demo file.
    function restoreSegments(baseSegments, savedSegments) {
        return baseSegments.map(function (base, i) {
            var saved = savedSegments[i];
            var seg = Object.assign({}, base, saved);
            seg.text = base.text;
            seg.first_pass = saved['first-pass-rated'];
            return seg;
        });
    }

    function loadPayload() {
        var payload = JSON.parse(JSON.stringify(window.DEMO_PAYLOAD));
        var stored = localStorage.getItem(STORAGE_KEY);
        if (stored) payload.rated_texts = restoreSegments(payload.rated_texts, JSON.parse(stored).segments);
        return payload;
    }

    function saveRatings(text) {
        if (!resetting) localStorage.setItem(STORAGE_KEY, text);
    }

    function jsonResponse(body) {
        return Promise.resolve(new Response(JSON.stringify(body), {
            status: 200, headers: { 'Content-Type': 'application/json' },
        }));
    }

    var realFetch = window.fetch.bind(window);
    window.fetch = function (url, options) {
        var path = String(url);
        if (/^\/api\/rate\/[^/]+\/save$/.test(path)) {
            saveRatings(options.body);
            return jsonResponse({ success: true });
        }
        if (/^\/api\/rate\/[^/]+$/.test(path)) return jsonResponse(loadPayload());
        if (path.indexOf('/api/') === 0) return jsonResponse({ success: true });
        return realFetch(url, options);
    };

    // the page's beforeunload beacon carries the same save payload
    navigator.sendBeacon = function (url, blob) {
        blob.text().then(saveRatings);
        return true;
    };

    window.rbenchDemoReset = function () {
        resetting = true;
        localStorage.removeItem(STORAGE_KEY);
        window.location.reload();
    };
})();

// Connection test button on the settings page; does nothing elsewhere.
(function () {
    'use strict';
    var button = document.getElementById('openwrt-wan-test');
    if (!button) return;
    var result = document.getElementById('openwrt-wan-result');

    button.addEventListener('click', async function () {
        button.disabled = true;
        var data = { ok: false };
        try {
            var response = await fetch(docsightUrl('/api/openwrt-wan/test'), { method: 'POST' });
            data = await response.json();
        } catch (e) { /* shown as failed below */ }
        result.textContent = data.ok
            ? (data.up ? button.dataset.up : button.dataset.down)
            : button.dataset.failed;
        result.className = 'test-result ' + (data.ok ? 'test-ok' : 'test-fail');
        result.style.display = 'flex';
        button.disabled = false;
    });
})();

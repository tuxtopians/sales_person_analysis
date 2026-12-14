// Drop a stale Desk Page cache that predates achievement-band CSS/JS.
(function () {
	const key = "_page:sales-person-wise-analysis";
	try {
		const raw = localStorage.getItem(key);
		if (raw && raw.indexOf("spa-colour-v10") === -1) {
			localStorage.removeItem(key);
		}
	} catch (err) {
		// Ignore private-mode / quota failures.
	}
})();

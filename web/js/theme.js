// Apply the saved theme before first paint (no flash). 'auto' follows the OS.
// A separate file, loaded without type=module, so the content security policy needs no inline script.
try {
  var t = JSON.parse(localStorage.getItem('compass.theme') || '"auto"');
  if (t === 'light' || t === 'dark') document.documentElement.setAttribute('data-theme', t);
} catch (e) { /* storage blocked: follow the OS */ }

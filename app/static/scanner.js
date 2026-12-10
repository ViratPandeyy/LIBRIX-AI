/* LIBRIX Phase 5 Smart Scanner
   Uses the rear camera, limits decoding to retail barcodes, validates EAN-13,
   and applies continuous autofocus / torch only when the device supports them.
*/
(() => {
  let scanner = null;
  let targetInput = null;
  let onDetected = null;
  let active = false;
  let lastAccepted = '';
  let lastAcceptedAt = 0;
  let torchEnabled = false;
  let activeTrack = null;

  const byId = (id) => document.getElementById(id);
  const statusEl = () => byId('librix-scan-status');
  const setStatus = (message, kind = '') => {
    const el = statusEl();
    if (el) {
      el.textContent = message;
      el.dataset.state = kind;
    }
  };

  function normaliseEAN(value) {
    return String(value || '').replace(/\D/g, '');
  }

  function isValidISBN13(value) {
    if (!/^97[89]\d{10}$/.test(value)) return false;
    const sum = value.slice(0, 12).split('').reduce((total, digit, index) => {
      return total + Number(digit) * (index % 2 === 0 ? 1 : 3);
    }, 0);
    return (10 - (sum % 10)) % 10 === Number(value[12]);
  }

  async function enhanceCameraIfSupported() {
    const video = byId('librix-reader')?.querySelector('video');
    activeTrack = video?.srcObject?.getVideoTracks?.()[0] || null;
    if (!activeTrack) return;

    // Continuous focus helps keep the narrow ISBN bars sharp while the book moves.
    try {
      const capabilities = activeTrack.getCapabilities?.();
      const advanced = [];
      if (capabilities?.focusMode?.includes('continuous')) advanced.push({ focusMode: 'continuous' });
      // Ask for a clear 720p stream without forcing unsupported camera modes.
      await activeTrack.applyConstraints({
        width: { ideal: 1280 }, height: { ideal: 720 }, frameRate: { ideal: 24, max: 30 },
        advanced
      });
      const torchButton = byId('librix-torch');
      if (torchButton && capabilities?.torch) torchButton.hidden = false;
    } catch (_) {
      // Autofocus controls differ by browser/device; scanning still works without them.
    }
  }

  async function toggleTorch() {
    if (!activeTrack) return;
    try {
      torchEnabled = !torchEnabled;
      await activeTrack.applyConstraints({ advanced: [{ torch: torchEnabled }] });
      const button = byId('librix-torch');
      if (button) button.textContent = torchEnabled ? 'Turn light off' : 'Turn light on';
    } catch (_) {
      setStatus('This camera does not allow flash control in the current browser.');
      torchEnabled = false;
    }
  }

  function acceptScan(decodedText) {
    const digits = normaliseEAN(decodedText);
    if (!isValidISBN13(digits)) {
      setStatus('Barcode seen, but it is not a valid ISBN-13. Keep the full 978/979 barcode inside the frame.', 'warning');
      return;
    }

    const now = Date.now();
    // Prevent the same barcode being counted repeatedly across adjacent frames.
    if (digits === lastAccepted && now - lastAcceptedAt < 1400) return;
    lastAccepted = digits;
    lastAcceptedAt = now;

    if (typeof onDetected === 'function') {
      onDetected(digits);
      setStatus(`Captured ${digits}. Keep scanning, or finish the shelf audit.`, 'success');
      return;
    }

    if (targetInput) {
      targetInput.value = digits;
      targetInput.dispatchEvent(new Event('input', { bubbles: true }));
      targetInput.dispatchEvent(new Event('change', { bubbles: true }));
      setStatus(`ISBN captured: ${digits}. Review the student and confirm the transaction.`, 'success');
      stopLibrixScanner();
      targetInput.focus();
    }
  }

  async function startLibrixScanner(targetId, detectedCallback) {
    const box = byId('librix-scanner');
    const torchButton = byId('librix-torch');
    if (!box || !byId('librix-reader')) return;

    targetInput = targetId ? byId(targetId) : null;
    onDetected = typeof detectedCallback === 'function' ? detectedCallback : null;
    box.hidden = false;
    if (torchButton) { torchButton.hidden = true; torchButton.textContent = 'Turn light on'; }
    setStatus('Checking camera access…');

    const localHost = ['localhost', '127.0.0.1', '::1'].includes(window.location.hostname);
    if (!window.isSecureContext && !localHost) {
      setStatus('HTTPS is required on another device or network IP. Use localhost on this Mac or an HTTPS link on your phone.', 'error');
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      setStatus('Camera access is unavailable. Use a current version of Safari or Chrome.', 'error');
      return;
    }
    if (!window.Html5Qrcode || !window.Html5QrcodeSupportedFormats) {
      setStatus('The barcode scanner library did not load. Check your internet connection and reload.', 'error');
      return;
    }
    if (scanner) await stopLibrixScanner();

    scanner = new Html5Qrcode('librix-reader', {
      formatsToSupport: [
        Html5QrcodeSupportedFormats.EAN_13,
        Html5QrcodeSupportedFormats.EAN_8,
        Html5QrcodeSupportedFormats.UPC_A,
        Html5QrcodeSupportedFormats.UPC_E
      ],
      // Use the browser's native BarcodeDetector when available; html5-qrcode
      // falls back to its bundled decoder on browsers without native support.
      useBarCodeDetectorIfSupported: true,
      verbose: false
    });

    try {
      await scanner.start(
        { facingMode: 'environment' },
        {
          fps: 10,
          // A wider horizontal region accommodates the full EAN-13 bars and quiet zones.
          qrbox: (viewWidth, viewHeight) => ({
            width: Math.max(280, Math.min(Math.floor(viewWidth * 0.94), 760)),
            height: Math.max(150, Math.min(Math.floor(viewHeight * 0.62), 320))
          }),
          aspectRatio: 4 / 3,
          // The rear camera is not mirrored; skipping mirrored-frame retries
          // avoids wasting decode cycles. The preview is deliberately unmirrored too.
          disableFlip: true
        },
        acceptScan,
        () => {}
      );
      active = true;
      lastAccepted = '';
      lastAcceptedAt = 0;
      setStatus('Camera ready. Hold the book steady, keep the whole barcode visible, and avoid glare.');
      await enhanceCameraIfSupported();
    } catch (err) {
      const detail = err?.message || String(err);
      setStatus(/permission|denied|notallowed/i.test(detail)
        ? `Camera permission was denied. Allow camera access for this site, then retry. ${detail}`
        : `Could not start the camera. Check that another app is not using it. ${detail}`, 'error');
      try { scanner?.clear(); } catch (_) {}
      scanner = null;
      active = false;
    }
  }

  async function stopLibrixScanner() {
    const box = byId('librix-scanner');
    if (scanner) {
      try { if (active || scanner.isScanning) await scanner.stop(); } catch (_) {}
      try { scanner.clear(); } catch (_) {}
      scanner = null;
    }
    active = false;
    activeTrack = null;
    torchEnabled = false;
    const reader = byId('librix-reader');
    if (reader) reader.innerHTML = '';
    const torchButton = byId('librix-torch');
    if (torchButton) torchButton.hidden = true;
    if (box) box.hidden = true;
  }

  // Keyboard-wedge scanners type a barcode and send Enter. Route their value
  // through the same ISBN validation and callback used by the camera scanner.
  window.acceptLibrixHardwareScan = function(value, targetId, detectedCallback) {
    targetInput = targetId ? byId(targetId) : null;
    onDetected = typeof detectedCallback === 'function' ? detectedCallback : null;
    acceptScan(value);
  };

  window.startLibrixScanner = startLibrixScanner;
  window.stopLibrixScanner = stopLibrixScanner;
  window.toggleLibrixTorch = toggleTorch;
})();

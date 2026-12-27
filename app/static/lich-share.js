// Copy /lich Zalo PNG directly into clipboard memory (strict CSP: external 'self', zero inline JS).
document.addEventListener("click", async (ev) => {
  const btn = ev.target.closest("[data-zalo-copy]");
  if (!btn) return;
  ev.preventDefault();
  const url = btn.getAttribute("data-zalo-copy");
  const filename = btn.getAttribute("data-zalo-filename") || "lich_zalo.png";
  const toast = document.getElementById("lich-toast");
  const origText = btn.textContent;

  const showToast = (msg, isErr) => {
    if (!toast) return;
    toast.className = isErr ? "lich-toast lich-toast-err" : "lich-toast lich-toast-ok";
    toast.textContent = msg;
  };

  btn.disabled = true;
  btn.textContent = "⏳ Đang tạo ảnh...";

  try {
    const resp = await fetch(url, { credentials: "same-origin" });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    const blob = await resp.blob();

    if (navigator.clipboard && window.ClipboardItem) {
      await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
      btn.textContent = "✓ Đã copy ảnh";
      showToast("✓ Đã copy ảnh vào bộ nhớ — mở Zalo và bấm Cmd+V / Ctrl+V để dán gửi ngay!", false);
      setTimeout(() => { btn.textContent = origText; }, 2200);
      return;
    }

    // Fallback: download PNG if browser lacks ClipboardItem image support
    const dlUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = dlUrl;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(dlUrl);
    btn.textContent = origText;
    showToast("Trình duyệt không hỗ trợ copy ảnh — đã tải file PNG về máy.", false);
  } catch (err) {
    btn.textContent = origText;
    showToast("Không thể copy ảnh Zalo: " + (err && err.message ? err.message : "lỗi kết nối"), true);
  } finally {
    btn.disabled = false;
  }
});

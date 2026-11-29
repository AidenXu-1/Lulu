"use strict";

// Both collection pages present the same browser session and login operation.
function renderCollectionLogin(status, button, state) {
  const {loginLabel, loginActive, loginBusy, loginSaving, loginBlockReason, pending, reading} = state;
  const saved = ["已登录", "已保存浏览器登录"].includes(loginLabel);
  const caption = loginSaving ? "正在更新登录" : loginActive ? "等待浏览器登录" : loginBusy ? "登录处理中" : loginLabel;
  status.dataset.connected = String(saved);
  const text = status.querySelector("span");
  if (text.textContent !== caption) text.textContent = caption;
  button.textContent = loginSaving ? "正在更新…" : loginActive ? "取消登录" : saved ? "检查登录" : "登录";
  button.disabled = loginSaving || pending || reading || (!loginActive && (loginBusy || Boolean(loginBlockReason)));
  button.title = loginSaving ? "正在保存或清除登录信息，开始处理后无法取消。" :
    loginActive ? "取消本次登录" : loginBlockReason || "在 Lulu 专用浏览器中检查抖音登录，评论和主页采集共用";
}

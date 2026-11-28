import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import "./index.css";

// 桌面端不需要浏览器默认的右键菜单干扰
window.addEventListener("contextmenu", (event) => {
  const target = event.target as HTMLElement;
  if (!target.closest("input, textarea")) event.preventDefault();
});

ReactDOM.createRoot(document.getElementById("root") as HTMLElement).render(
  <React.StrictMode>
    <App />
  </React.StrictMode>,
);

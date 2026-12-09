import { App as AntApp, ConfigProvider } from "antd";
import zhCN from "antd/locale/zh_CN";
import { BrowserRouter, Navigate, Route, Routes } from "react-router-dom";
import { Library } from "./pages/Library";
import { NoteReader } from "./pages/NoteReader";
import { PaperDetail } from "./pages/PaperDetail";
import { SearchWorkspace } from "./pages/SearchWorkspace";

export default function App() {
  return (
    <ConfigProvider
      locale={zhCN}
      theme={{
        token: {
          colorPrimary: "#0f766e",
          colorInfo: "#0f766e",
          colorText: "#22303c",
          colorTextSecondary: "#667085",
          colorBgBase: "#f6f3ed",
          colorBorder: "#e5dfd4",
          borderRadius: 10,
          fontFamily:
            '"Inter", "Segoe UI", "PingFang SC", "Microsoft YaHei", system-ui, sans-serif',
          controlHeight: 38,
        },
        components: {
          Button: {
            fontWeight: 560,
            primaryShadow: "none",
          },
          Input: { activeBorderColor: "#0f766e", hoverBorderColor: "#9bc7c1" },
          Select: { optionSelectedBg: "#e7f2ef" },
          Tabs: { inkBarColor: "#0f766e", itemSelectedColor: "#0f766e" },
          Modal: { borderRadiusLG: 16 },
          Tag: { defaultBg: "#f4f1ea" },
        },
      }}
    >
      <AntApp>
        <BrowserRouter>
          <Routes>
            <Route path="/" element={<Library />} />
            <Route path="/search" element={<SearchWorkspace />} />
            <Route path="/papers/:id" element={<PaperDetail />} />
            <Route path="/papers/:id/note" element={<NoteReader />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </BrowserRouter>
      </AntApp>
    </ConfigProvider>
  );
}

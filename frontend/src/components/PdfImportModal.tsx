import { InboxOutlined } from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Modal,
  Progress,
  Radio,
  Select,
  Spin,
  Tag,
  Upload,
} from "antd";
import { useEffect, useMemo, useState } from "react";
import {
  api,
  errorDetail,
  errorMessage,
} from "../api/client";
import type { Paper, PdfAnalyzeResponse } from "../types";
import {
  authorsText,
  relevanceClass,
  relevanceLabel,
  venueTagStyle,
} from "../lib/format";

interface Props {
  open: boolean;
  onClose: () => void;
  onImported: () => void;
  allPapers: Paper[];
}

export function PdfImportModal({ open, onClose, onImported, allPapers }: Props) {
  const { message, modal } = App.useApp();
  const [analyzing, setAnalyzing] = useState(false);
  const [attaching, setAttaching] = useState(false);
  const [analysis, setAnalysis] = useState<PdfAnalyzeResponse | null>(null);
  const [selectedId, setSelectedId] = useState<string | undefined>();
  const [error, setError] = useState<string | null>(null);
  const [fileName, setFileName] = useState<string>("");

  useEffect(() => {
    if (!open) {
      setAnalyzing(false);
      setAttaching(false);
      setAnalysis(null);
      setSelectedId(undefined);
      setError(null);
      setFileName("");
    }
  }, [open]);

  const selectedPaper = useMemo(
    () => allPapers.find((paper) => paper.id === selectedId),
    [allPapers, selectedId],
  );

  const selectOptions = useMemo(
    () =>
      allPapers
        .slice()
        .sort((a, b) =>
          `${a.venue.display_name} ${a.title}`.localeCompare(
            `${b.venue.display_name} ${b.title}`,
          ),
        )
        .map((paper) => ({
          value: paper.id,
          label: `${paper.title} · ${paper.venue.display_name}`,
        })),
    [allPapers],
  );

  async function analyze(file: File) {
    if (file.size > 100 * 1024 * 1024) {
      message.error("PDF 超过 100MB 限制");
      return;
    }
    setFileName(file.name);
    setError(null);
    setAnalyzing(true);
    setAnalysis(null);
    setSelectedId(undefined);
    try {
      const result = await api.analyzePdf(file);
      setAnalysis(result);
      if (result.candidates.length) {
        setSelectedId(result.candidates[0].id);
      }
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setAnalyzing(false);
    }
  }

  async function attach(force = false) {
    if (!analysis || !selectedId) return;
    setAttaching(true);
    try {
      const result = await api.attachImportedPdf({
        token: analysis.token,
        paper_id: selectedId,
        filename: analysis.filename,
        force,
      });
      message.success(
        `已挂载到《${result.paper_title || selectedPaper?.title || "文献"}》`,
      );
      onImported();
      onClose();
    } catch (err) {
      const detail = errorDetail(err);
      if (detail?.code === "title_mismatch") {
        modal.confirm({
          title: "标题与所选文献不一致，仍然挂载？",
          width: 520,
          content: (
            <div className="mismatch-content">
              <div>
                <strong>PDF 识别标题：</strong>
                {String(detail.extracted_title || "未能识别")}
              </div>
              <div>
                <strong>所选文献：</strong>
                {selectedPaper?.title || selectedId}
              </div>
              <div className="muted">
                相似度 {Math.round(Number(detail.similarity || 0) * 100)}%。
                若是扫描件或元数据异常，可以仍然挂载。
              </div>
            </div>
          ),
          okText: "仍然挂载",
          cancelText: "返回检查",
          onOk: () => attach(true),
        });
      } else {
        message.error(errorMessage(err));
      }
    } finally {
      setAttaching(false);
    }
  }

  return (
    <Modal
      open={open}
      onCancel={onClose}
      title="导入 PDF 到文献库"
      width={780}
      maskClosable={false}
      destroyOnHidden
      footer={[
        <Button key="cancel" onClick={onClose}>
          取消
        </Button>,
        <Button
          key="attach"
          type="primary"
          loading={attaching}
          disabled={!analysis || !selectedId || analyzing}
          onClick={() => attach(false)}
        >
          挂载到该文献
        </Button>,
      ]}
    >
      <div className="import-modal-body">
        <Alert
          type="info"
          showIcon
          message="论文 PDF 需要你自己下载"
          description="选择本地 PDF 后，PaperLens 会读取首页标题，并推荐库内最匹配的文献。文件只保存在本机。"
        />

        <Upload.Dragger
          accept=".pdf,application/pdf"
          maxCount={1}
          showUploadList={false}
          disabled={analyzing || attaching}
          beforeUpload={(file) => {
            void analyze(file);
            return false;
          }}
          className="pdf-dragger"
        >
          <p className="ant-upload-drag-icon">
            <InboxOutlined />
          </p>
          <p className="ant-upload-text">点击或拖拽 PDF 到这里</p>
          <p className="ant-upload-hint">
            {fileName
              ? `当前文件：${fileName}（可重新选择）`
              : "支持 100MB 以内的 PDF；不会上传到任何第三方服务"}
          </p>
        </Upload.Dragger>

        {analyzing && (
          <div className="analyze-progress">
            <Spin />
            <span>正在读取 PDF 首页并匹配文献…</span>
          </div>
        )}

        {error && (
          <Alert
            type="error"
            showIcon
            message="识别失败"
            description={error}
          />
        )}

        {analysis && (
          <div className="analysis-result">
            <div className="extracted-block">
              <div className="section-eyebrow">PDF 识别结果</div>
              <div className="extracted-title">
                {analysis.extracted.title || "未能可靠识别标题"}
              </div>
              <div className="extracted-meta">
                {analysis.extracted.authors_raw && (
                  <span>{analysis.extracted.authors_raw}</span>
                )}
                <Tag>{analysis.extracted.page_count} 页</Tag>
                {analysis.extracted.doi && (
                  <span className="mono">DOI: {analysis.extracted.doi}</span>
                )}
              </div>
            </div>

            <div className="section-eyebrow">推荐匹配</div>
            {analysis.candidates.length ? (
              <Radio.Group
                value={selectedId}
                onChange={(event) => setSelectedId(event.target.value)}
                className="candidate-list"
              >
                {analysis.candidates.map((candidate) => (
                  <label
                    key={candidate.id}
                    className={`candidate-item ${
                      selectedId === candidate.id ? "is-selected" : ""
                    }`}
                  >
                    <Radio value={candidate.id} />
                    <div className="candidate-body">
                      <div className="candidate-head">
                        <Tag
                          className="venue-tag"
                          style={venueTagStyle(
                            allPapers.find((p) => p.id === candidate.id)?.venue
                              .color,
                          )}
                        >
                          {candidate.venue_name} {candidate.venue_year}
                        </Tag>
                        <span
                          className={`relevance-pill ${
                            relevanceClass[candidate.relevance]
                          }`}
                        >
                          {relevanceLabel[candidate.relevance]}
                        </span>
                        {candidate.pdf_status === "local" && (
                          <Tag color="green">已有 PDF</Tag>
                        )}
                        <span className="similarity">
                          匹配 {Math.round(candidate.similarity * 100)}%
                        </span>
                      </div>
                      <div className="candidate-title">{candidate.title}</div>
                      <div className="candidate-authors">
                        {authorsText(candidate.authors)}
                      </div>
                      <Progress
                        percent={Math.round(candidate.similarity * 100)}
                        showInfo={false}
                        size="small"
                        strokeColor="#0f766e"
                      />
                    </div>
                  </label>
                ))}
              </Radio.Group>
            ) : (
              <Alert
                type="warning"
                showIcon
                message="没有找到高置信度匹配"
                description="可以在下方手动选择文献，或先去创建该文献条目。"
              />
            )}

            <div className="manual-select">
              <span className="manual-label">或手动选择文献</span>
              <Select
                showSearch
                allowClear
                value={selectedId}
                placeholder="搜索标题 / 会议"
                optionFilterProp="label"
                options={selectOptions}
                onChange={(value) => setSelectedId(value)}
                listHeight={280}
              />
            </div>

            {selectedPaper && (
              <div className="selected-summary">
                <div>
                  <strong>{selectedPaper.title}</strong>
                  <div className="muted">
                    {selectedPaper.venue.display_name} ·{" "}
                    {authorsText(selectedPaper.authors)}
                  </div>
                </div>
                {selectedPaper.has_pdf && (
                  <Alert
                    type="warning"
                    showIcon
                    message="该文献已有 PDF，挂载后将替换（旧文件保留备份）"
                  />
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </Modal>
  );
}

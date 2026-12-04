import { Crepe } from "@milkdown/crepe";
import { replaceAll } from "@milkdown/kit/utils";
import {
  forwardRef,
  useEffect,
  useImperativeHandle,
  useRef,
} from "react";

export interface NoteEditorHandle {
  replaceContent: (markdown: string) => void;
  getMarkdown: () => string;
  focus: () => void;
}

interface Props {
  paperId: string;
  initialMarkdown: string;
  onChange: (markdown: string) => void;
  onReady?: () => void;
  onUpload: (file: File) => Promise<string>;
  onUploadError?: (error: unknown) => void;
}

export const NoteEditor = forwardRef<NoteEditorHandle, Props>(
  function NoteEditor(
    { paperId, initialMarkdown, onChange, onReady, onUpload, onUploadError },
    ref,
  ) {
    const hostRef = useRef<HTMLDivElement | null>(null);
    const crepeRef = useRef<Crepe | null>(null);
    const readyRef = useRef(false);
    const ignoreNextRef = useRef<string | null>(null);
    const initialRef = useRef(initialMarkdown);
    const onChangeRef = useRef(onChange);
    const onReadyRef = useRef(onReady);
    const onUploadRef = useRef(onUpload);
    const onUploadErrorRef = useRef(onUploadError);

    useEffect(() => {
      onChangeRef.current = onChange;
      onReadyRef.current = onReady;
      onUploadRef.current = onUpload;
      onUploadErrorRef.current = onUploadError;
    });

    useEffect(() => {
      const host = hostRef.current;
      if (!host) return;

      // StrictMode 双挂载时每个实例使用独立容器，避免两个编辑器争用同一个 DOM。
      const mount = document.createElement("div");
      mount.className = "note-editor-mount";
      host.appendChild(mount);

      let disposed = false;
      let created = false;

      const crepe = new Crepe({
        root: mount,
        defaultValue: initialRef.current,
        featureConfigs: {
          [Crepe.Feature.ImageBlock]: {
            onUpload: async (file: File) => {
              try {
                return await onUploadRef.current(file);
              } catch (error) {
                onUploadErrorRef.current?.(error);
                throw error;
              }
            },
          },
          [Crepe.Feature.Placeholder]: {
            text: "开始写笔记… 支持标题、表格、代码块，可直接粘贴截图",
            mode: "doc",
          },
        },
      });

      crepe.on((listener) => {
        listener.markdownUpdated((_ctx, markdown) => {
          if (ignoreNextRef.current !== null && markdown === ignoreNextRef.current) {
            ignoreNextRef.current = null;
            return;
          }
          onChangeRef.current(markdown);
        });
      });

      crepeRef.current = crepe;

      void (async () => {
        try {
          await crepe.create();
        } catch {
          mount.remove();
          return;
        }
        if (disposed) {
          await crepe.destroy().catch(() => undefined);
          mount.remove();
          return;
        }
        created = true;
        readyRef.current = true;
        onReadyRef.current?.();
      })();

      return () => {
        disposed = true;
        readyRef.current = false;
        if (crepeRef.current === crepe) crepeRef.current = null;
        if (created) {
          void crepe
            .destroy()
            .catch(() => undefined)
            .finally(() => mount.remove());
        }
      };
      // 只按论文重建编辑器；外部内容更新通过 replaceContent 完成。
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [paperId]);

    useImperativeHandle(ref, () => ({
      replaceContent(markdown: string) {
        const crepe = crepeRef.current;
        if (!crepe || !readyRef.current) return;
        ignoreNextRef.current = markdown;
        crepe.editor.action(replaceAll(markdown));
        window.setTimeout(() => {
          if (ignoreNextRef.current === markdown) ignoreNextRef.current = null;
        }, 800);
      },
      getMarkdown() {
        try {
          return crepeRef.current?.getMarkdown() ?? "";
        } catch {
          return "";
        }
      },
      focus() {
        hostRef.current?.querySelector<HTMLElement>(".ProseMirror")?.focus();
      },
    }));

    return <div className="note-editor-host" ref={hostRef} />;
  },
);

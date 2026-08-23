import { useState } from "react";
import {
  ChevronRight,
  ChevronDown,
  Folder,
  FolderOpen,
  FileCode2,
  FileText,
} from "lucide-react";

const buildTree = (files) => {
  const root = {};

  files.forEach((file) => {
    const parts = file.path.split("/");
    let current = root;

    parts.forEach((part, index) => {
      const isFile = index === parts.length - 1;

      if (!current[part]) {
        current[part] = {
          name: part,
          type: isFile ? "file" : "folder",
          children: {},
          file: isFile ? file : null,
        };
      }

      current = current[part].children;
    });
  });

  return root;
};

const FileTreeNode = ({
  name,
  node,
  level,
  onFileSelect,
  selectedFile,
}) => {
  const [expanded, setExpanded] = useState(level < 1);

  const isFolder = node.type === "folder";

  const children = Object.values(node.children || {}).sort(
    (a, b) => {
      if (a.type === b.type) {
        return a.name.localeCompare(b.name);
      }

      return a.type === "folder" ? -1 : 1;
    }
  );

  if (isFolder) {
    return (
      <div>
        <button
          type="button"
          onClick={() => setExpanded(!expanded)}
          className="flex w-full items-center gap-1 rounded-lg px-2 py-1.5 text-left text-xs text-slate-600 transition hover:bg-slate-50 hover:text-slate-900"
          style={{ paddingLeft: `${level * 14 + 8}px` }}
        >
          {expanded ? (
            <ChevronDown size={14} />
          ) : (
            <ChevronRight size={14} />
          )}

          {expanded ? (
            <FolderOpen
              size={16}
              className="text-purple-500"
            />
          ) : (
            <Folder
              size={16}
              className="text-purple-500"
            />
          )}

          <span className="truncate font-medium">
            {name}
          </span>
        </button>

        {expanded && (
          <div>
            {children.map((child) => (
              <FileTreeNode
                key={child.name}
                name={child.name}
                node={child}
                level={level + 1}
                onFileSelect={onFileSelect}
                selectedFile={selectedFile}
              />
            ))}
          </div>
        )}
      </div>
    );
  }

  const isSelected =
    selectedFile?.path === node.file?.path;

  const isCodeFile = [
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".py",
    ".java",
    ".cpp",
    ".c",
    ".go",
    ".rs",
    ".css",
    ".scss",
    ".html",
    ".vue",
    ".svelte",
  ].some((extension) =>
    name.toLowerCase().endsWith(extension)
  );

  return (
    <button
      type="button"
      onClick={() => onFileSelect(node.file)}
      className={`flex w-full items-center gap-2 rounded-lg py-1.5 text-left text-xs transition ${
        isSelected
          ? "bg-purple-50 font-semibold text-purple-700"
          : "text-slate-600 hover:bg-slate-50 hover:text-slate-900"
      }`}
      style={{ paddingLeft: `${level * 14 + 22}px` }}
    >
      {isCodeFile ? (
        <FileCode2
          size={15}
          className={
            isSelected
              ? "text-purple-600"
              : "text-slate-400"
          }
        />
      ) : (
        <FileText
          size={15}
          className={
            isSelected
              ? "text-purple-600"
              : "text-slate-400"
          }
        />
      )}

      <span className="truncate">
        {name}
      </span>
    </button>
  );
};

const FileTree = ({
  files,
  onFileSelect,
  selectedFile,
}) => {
  const tree = buildTree(files);

  const nodes = Object.values(tree).sort(
    (a, b) => {
      if (a.type === b.type) {
        return a.name.localeCompare(b.name);
      }

      return a.type === "folder" ? -1 : 1;
    }
  );

  return (
    <div className="space-y-0.5">
      {nodes.map((node) => (
        <FileTreeNode
          key={node.name}
          name={node.name}
          node={node}
          level={0}
          onFileSelect={onFileSelect}
          selectedFile={selectedFile}
        />
      ))}
    </div>
  );
};

export default FileTree;
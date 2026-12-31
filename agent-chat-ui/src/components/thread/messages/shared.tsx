import {
  XIcon,
  SendHorizontal,
  RefreshCcw,
  Pencil,
  Copy,
  CopyCheck,
  ChevronLeft,
  ChevronRight,
  ThumbsUp,
  ThumbsDown,
} from "lucide-react";
import { TooltipIconButton } from "../tooltip-icon-button";
import { AnimatePresence, motion } from "framer-motion";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { getApiKey } from "@/lib/api-key";
import { toast } from "sonner";

function ContentCopyable({
  content,
  disabled,
}: {
  content: string;
  disabled: boolean;
}) {
  const [copied, setCopied] = useState(false);

  const handleCopy = (e: React.MouseEvent<HTMLButtonElement, MouseEvent>) => {
    e.stopPropagation();
    navigator.clipboard.writeText(content);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <TooltipIconButton
      onClick={(e) => handleCopy(e)}
      variant="ghost"
      tooltip="Copy content"
      disabled={disabled}
    >
      <AnimatePresence
        mode="wait"
        initial={false}
      >
        {copied ? (
          <motion.div
            key="check"
            initial={{ opacity: 0, scale: 0.8 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.8 }}
            transition={{ duration: 0.15 }}
          >
            <CopyCheck className="text-green-500" />
          </motion.div>
        ) : (
          <motion.div
            key="copy"
            initial={{ opacity: 0, scale: 0.8 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.8 }}
            transition={{ duration: 0.15 }}
          >
            <Copy />
          </motion.div>
        )}
      </AnimatePresence>
    </TooltipIconButton>
  );
}

const FEEDBACK_KEYS = ["thumbs_up", "thumbs_down"] as const;
type FeedbackKey = (typeof FEEDBACK_KEYS)[number];

const tokenCache = new Map<string, Promise<Record<FeedbackKey, string>>>();

async function getFeedbackUrls(
  runId: string,
  apiUrl: string,
): Promise<Record<FeedbackKey, string>> {
  const cached = tokenCache.get(runId);
  if (cached) return cached;

  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  const apiKey = getApiKey();
  if (apiKey) headers["X-Api-Key"] = apiKey;

  const promise = fetch(`${apiUrl}/feedback_tokens`, {
    method: "POST",
    headers,
    body: JSON.stringify({
      run_id: runId,
      feedback_keys: FEEDBACK_KEYS,
    }),
  }).then(async (r) => {
    if (!r.ok) throw new Error(`Mint tokens ${r.status}: ${await r.text()}`);
    return (await r.json()) as Record<FeedbackKey, string>;
  });

  tokenCache.set(runId, promise);
  promise.catch(() => tokenCache.delete(runId));
  return promise;
}

function FeedbackButtons({
  runId,
  disabled,
}: {
  runId?: string;
  disabled: boolean;
}) {
  const [feedback, setFeedback] = useState<"up" | "down" | null>(null);
  const [isSubmitting, setIsSubmitting] = useState(false);

  const handleFeedback = async (type: "up" | "down") => {
    if (isSubmitting) return;

    if (!runId) {
      toast.error("Feedback unavailable", {
        description: "No LangSmith run_id is attached to this message yet.",
        duration: 3000,
      });
      return;
    }

    setIsSubmitting(true);
    try {
      setFeedback(type);

      const apiUrl =
        (typeof window !== "undefined"
          ? new URLSearchParams(window.location.search).get("apiUrl")
          : null) ||
        process.env.NEXT_PUBLIC_API_URL ||
        "";

      const urls = await getFeedbackUrls(runId, apiUrl);
      const url = urls[type === "up" ? "thumbs_up" : "thumbs_down"];
      if (!url) throw new Error(`No presigned URL for ${type}`);

      const response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ score: 1 }),
      });

      if (!response.ok) {
        const detail = await response.text();
        throw new Error(`LangSmith ${response.status}: ${detail}`);
      }

      toast.success(
        type === "up" ? "Thanks for your feedback!" : "Feedback recorded",
        { duration: 2000 }
      );
    } catch (error) {
      console.error("Error submitting feedback:", error);
      toast.error("Failed to save feedback", {
        description: error instanceof Error ? error.message : "Please try again",
        duration: 3000,
      });
      setFeedback(null);
    } finally {
      setIsSubmitting(false);
    }
  };

  return (
    <div className="flex items-center gap-1">
      <TooltipIconButton
        onClick={() => handleFeedback("up")}
        variant="ghost"
        tooltip="Good response"
        disabled={disabled || isSubmitting || feedback !== null}
        className={feedback === "up" ? "text-green-500" : ""}
      >
        <ThumbsUp className={feedback === "up" ? "fill-current" : ""} />
      </TooltipIconButton>
      <TooltipIconButton
        onClick={() => handleFeedback("down")}
        variant="ghost"
        tooltip="Bad response"
        disabled={disabled || isSubmitting || feedback !== null}
        className={feedback === "down" ? "text-red-500" : ""}
      >
        <ThumbsDown className={feedback === "down" ? "fill-current" : ""} />
      </TooltipIconButton>
    </div>
  );
}

export function BranchSwitcher({
  branch,
  branchOptions,
  onSelect,
  isLoading,
}: {
  branch: string | undefined;
  branchOptions: string[] | undefined;
  onSelect: (branch: string) => void;
  isLoading: boolean;
}) {
  if (!branchOptions || !branch) return null;
  const index = branchOptions.indexOf(branch);

  return (
    <div className="flex items-center gap-2">
      <Button
        variant="ghost"
        size="icon"
        className="size-6 p-1"
        onClick={() => {
          const prevBranch = branchOptions[index - 1];
          if (!prevBranch) return;
          onSelect(prevBranch);
        }}
        disabled={isLoading}
      >
        <ChevronLeft />
      </Button>
      <span className="text-sm">
        {index + 1} / {branchOptions.length}
      </span>
      <Button
        variant="ghost"
        size="icon"
        className="size-6 p-1"
        onClick={() => {
          const nextBranch = branchOptions[index + 1];
          if (!nextBranch) return;
          onSelect(nextBranch);
        }}
        disabled={isLoading}
      >
        <ChevronRight />
      </Button>
    </div>
  );
}

export function CommandBar({
  content,
  runId,
  isHumanMessage,
  isAiMessage,
  isEditing,
  setIsEditing,
  handleSubmitEdit,
  handleRegenerate,
  isLoading,
}: {
  content: string;
  runId?: string;
  isHumanMessage?: boolean;
  isAiMessage?: boolean;
  isEditing?: boolean;
  setIsEditing?: React.Dispatch<React.SetStateAction<boolean>>;
  handleSubmitEdit?: () => void;
  handleRegenerate?: () => void;
  isLoading: boolean;
}) {
  if (isHumanMessage && isAiMessage) {
    throw new Error(
      "Can only set one of isHumanMessage or isAiMessage to true, not both.",
    );
  }

  if (!isHumanMessage && !isAiMessage) {
    throw new Error(
      "One of isHumanMessage or isAiMessage must be set to true.",
    );
  }

  if (
    isHumanMessage &&
    (isEditing === undefined ||
      setIsEditing === undefined ||
      handleSubmitEdit === undefined)
  ) {
    throw new Error(
      "If isHumanMessage is true, all of isEditing, setIsEditing, and handleSubmitEdit must be set.",
    );
  }

  const showEdit =
    isHumanMessage &&
    isEditing !== undefined &&
    !!setIsEditing &&
    !!handleSubmitEdit;

  if (isHumanMessage && isEditing && !!setIsEditing && !!handleSubmitEdit) {
    return (
      <div className="flex items-center gap-2">
        <TooltipIconButton
          disabled={isLoading}
          tooltip="Cancel edit"
          variant="ghost"
          onClick={() => {
            setIsEditing(false);
          }}
        >
          <XIcon />
        </TooltipIconButton>
        <TooltipIconButton
          disabled={isLoading}
          tooltip="Submit"
          variant="secondary"
          onClick={handleSubmitEdit}
        >
          <SendHorizontal />
        </TooltipIconButton>
      </div>
    );
  }

  return (
    <div className="flex items-center gap-2">
      <ContentCopyable
        content={content}
        disabled={isLoading}
      />
      {isAiMessage && runId && (
        <FeedbackButtons
          runId={runId}
          disabled={isLoading}
        />
      )}
      {isAiMessage && !!handleRegenerate && (
        <TooltipIconButton
          disabled={isLoading}
          tooltip="Refresh"
          variant="ghost"
          onClick={handleRegenerate}
        >
          <RefreshCcw />
        </TooltipIconButton>
      )}
      {showEdit && (
        <TooltipIconButton
          disabled={isLoading}
          tooltip="Edit"
          variant="ghost"
          onClick={() => {
            setIsEditing?.(true);
          }}
        >
          <Pencil />
        </TooltipIconButton>
      )}
    </div>
  );
}

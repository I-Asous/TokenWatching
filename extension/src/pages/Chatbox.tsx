import { useEffect, useState } from "react";
import { useOrchestrator } from "../api";

type ChatTurn = {
  id: number;
  prompt: string;
  result: string | null;
  status: "processing" | "complete" | "error";
  stage: string | null;
  wasOptimized: boolean | null;
  optimizationMessage: string | null;
  // the quick result came back and the LLM pass could still improve it
  canOptimizeFurther: boolean;
  // the "Make it clearer" (LLM pass) request is running
  optimizingFurther: boolean;
  // the result came from the LLM pass, not the free cleanup
  rewrittenByLlm: boolean;
};

type OrchestrationResponse = {
  finalPrompt: string;
  wasOptimized: boolean;
  error?: string | null;
  attempts?: Array<{ passed: boolean }>;
  canOptimizeFurther?: boolean;
};

const MAX_PROMPT_LENGTH = 20000;
const SHOW_COUNTER_WITHIN = 10000;

const STAGE_MESSAGES: Record<string, string> = {
  auditing: "Calculating cost",
  optimizing: "Optimizing prompt",
  validating: "Checking the meaning stayed the same",
};

// The loading icon with the stage the agents are on
function StageProgress({ stage }: { stage: string | null }) {
  return (
    <p className="progress" role="status">
      <span className="spinner" />
      {STAGE_MESSAGES[stage ?? ""] ?? "Working on your prompt…"}
    </p>
  );
}

// What to show under a result that wasn't optimized
function optimizationMessage(result: OrchestrationResponse) {
  if (result.error) return `Optimization failed: ${result.error}`;
  if (result.canOptimizeFurther) return "No filler to cut for free.";
  if (result.attempts?.length) return "No rewrite passed validation; original returned.";
  return "Original returned unchanged (no changes needed or no token savings).";
}

const promptExamples = [
  "Write a polite email asking my manager to move our meeting to tomorrow.",
  "Explain photosynthesis in simple terms for a middle school student.",
  "Help me plan a quick dinner using rice, vegetables, and eggs.",
  "Summarize these notes into three clear action items.",
];

function Chatbox() {
  const runOrchestrator = useOrchestrator();
  const [promptValue, setPromptValue] = useState("");
  const [promptExampleIndex, setPromptExampleIndex] = useState(0);
  const [showPromptExample, setShowPromptExample] = useState(true);
  const [isSending, setIsSending] = useState(false);
  const [sendMessage, setSendMessage] = useState("");
  const [sendError, setSendError] = useState("");
  const [turns, setTurns] = useState<ChatTurn[]>([]);

  useEffect(() => {
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
      const activeTab = tabs[0];
      if (!activeTab?.id) return;

      chrome.tabs.sendMessage(activeTab.id, { action: "get_chatgpt_text" }, (response) => {
        if (response?.promptText) setPromptValue(response.promptText);
      });
    });
  }, []);

  useEffect(() => {
    if (promptValue) {
      setShowPromptExample(false);
      return;
    }

    setShowPromptExample(true);
    let transitionTimer: number | undefined;
    const cycleTimer = window.setInterval(() => {
      setShowPromptExample(false);
      transitionTimer = window.setTimeout(() => {
        setPromptExampleIndex((index) => (index + 1) % promptExamples.length);
        setShowPromptExample(true);
      }, 300);
    }, 3600);

    return () => {
      window.clearInterval(cycleTimer);
      if (transitionTimer !== undefined) window.clearTimeout(transitionTimer);
    };
  }, [promptValue]);

  function setTurnStage(turnId: number, stage: string) {
    setTurns((previousTurns) => previousTurns.map((turn) => (turn.id === turnId ? { ...turn, stage } : turn)));
  }

  const charactersLeft = MAX_PROMPT_LENGTH - promptValue.length;
  const isTooLong = charactersLeft < 0;

  async function sendPrompt() {
    const txtPrompt = promptValue.trim();
    if (!txtPrompt) {
      setSendError("Enter a prompt first.");
      setSendMessage("");
      return;
    }
    if (isTooLong) {
      setSendError(`Prompts can be up to ${MAX_PROMPT_LENGTH.toLocaleString()} characters.`);
      setSendMessage("");
      return;
    }

    setIsSending(true);
    setSendError("");
    setSendMessage("");
    const turnId = Date.now();
    setTurns((previousTurns) => [
      ...previousTurns,
      {
        id: turnId, prompt: txtPrompt, result: null, status: "processing", stage: null, wasOptimized: null,
        optimizationMessage: null, canOptimizeFurther: false, optimizingFurther: false, rewrittenByLlm: false,
      },
    ]);

    try {
      const result = await runOrchestrator(
        { prompt: txtPrompt, target: "chatgpt" },
        (stage) => setTurnStage(turnId, stage),
      ) as OrchestrationResponse;

      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id === turnId
          ? {
              ...turn,
              result: result.finalPrompt,
              status: "complete",
              wasOptimized: result.wasOptimized,
              optimizationMessage: optimizationMessage(result),
              canOptimizeFurther: Boolean(result.canOptimizeFurther),
            }
          : turn,
      ));
      setPromptValue("");
      setSendMessage("Result ready.");
    } catch (error) {
      setSendError(error instanceof Error ? error.message : "Could not reach the backend");
      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id === turnId ? { ...turn, status: "error" } : turn,
      ));
    } finally {
      setIsSending(false);
    }
  }

  // Runs the LLM pass (Optimizer + Validator) on a turn's original prompt and replaces its quick result.
  // If it fails, the quick result stays and the error is shown. It's offered for a clearer prompt, not a cheaper one:
  // the free cleanup already cuts the filler, and the LLM calls cost more than the extra tokens it saves are worth
  // (phase5 eval: the same prompt would have to be sent 17-34 times to pay one pass back)
  async function optimizeFurther(turnId: number, txtPrompt: string) {
    setSendError("");
    setTurns((previousTurns) => previousTurns.map((turn) =>
      turn.id === turnId ? { ...turn, optimizingFurther: true, stage: null } : turn,
    ));

    try {
      const result = await runOrchestrator(
        { prompt: txtPrompt, target: "chatgpt", optimizeFurther: true },
        (stage) => setTurnStage(turnId, stage),
      ) as OrchestrationResponse;

      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id !== turnId
          ? turn
          // a full pass that found nothing better keeps the quick rewrite instead of going back to the original
          : !result.wasOptimized && turn.wasOptimized
            ? { ...turn, canOptimizeFurther: false, optimizingFurther: false }
            : {
                ...turn,
                result: result.finalPrompt,
                wasOptimized: result.wasOptimized,
                optimizationMessage: optimizationMessage(result),
                canOptimizeFurther: false,
                optimizingFurther: false,
                rewrittenByLlm: result.wasOptimized,
              },
      ));
    } catch (error) {
      setSendError(error instanceof Error ? error.message : "Could not reach the backend");
      setTurns((previousTurns) => previousTurns.map((turn) =>
        turn.id === turnId ? { ...turn, optimizingFurther: false } : turn,
      ));
    }
  }

  return (
    <div>
      <div className="Board1">
        <h4 className="enter">Enter Prompt</h4>

        <div className="chat-history">
          {turns.map((turn) => (
            <div className="chat-turn" key={turn.id}>
              <div className="chat-message user-message">
                <span className="message-label">You</span>
                <p>{turn.prompt}</p>
              </div>
              <div className="chat-message result-message">
                <span className="message-label">Result</span>
                {turn.status === "processing" && <StageProgress stage={turn.stage} />}
                {turn.status === "error" && <p>Could not generate a result. You can try again.</p>}
                {turn.status === "complete" && (
                  <>
                    <p>{turn.result}</p>
                    <small>
                      {turn.wasOptimized
                        ? turn.rewrittenByLlm ? "Rewritten for clarity" : "Filler cut for free"
                        : turn.optimizationMessage}
                    </small>
                    {turn.optimizingFurther && <StageProgress stage={turn.stage} />}
                    {turn.canOptimizeFurther && !turn.optimizingFurther && (
                      <button
                        type="button"
                        className="optimize-further-button"
                        onClick={() => optimizeFurther(turn.id, turn.prompt)}
                        title="An AI rewrite that makes the prompt clearer. It won't make it noticeably cheaper to send."
                      >
                        Make it clearer
                      </button>
                    )}
                  </>
                )}
              </div>
            </div>
          ))}
        </div>

        <div className="prompt-input-wrap">
          <textarea
            className="promptext"
            value={promptValue}
            aria-label="Enter a prompt"
            onChange={(event) => setPromptValue(event.target.value)}
          />
          {!promptValue && (
            <div
              className={`prompt-example${showPromptExample ? "" : " is-fading"}`}
              aria-hidden="true"
            >
              {promptExamples[promptExampleIndex]}
            </div>
          )}
          <button
            type="button"
            className="prompt-send-button"
            onClick={sendPrompt}
            disabled={isSending || isTooLong}
            aria-label={isSending ? "Sending prompt" : "Send prompt"}
            title={isSending ? "Sending..." : "Send prompt"}
          >
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="M5 12h14M12 5l7 7-7 7" />
            </svg>
          </button>
          {charactersLeft <= SHOW_COUNTER_WITHIN && (
            <span
              className={isTooLong ? "char-counter over-limit" : "char-counter"}
              aria-label={`${charactersLeft} characters left`}
            >
              {charactersLeft.toLocaleString()}
            </span>
          )}
        </div>
        {sendMessage && <p role="status">{sendMessage}</p>}
        {sendError && <p role="alert">{sendError}</p>}
      </div>
    </div>
  );
}

export default Chatbox;

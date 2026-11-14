// This is deliberately a small evidence check, not a second vagueness detector.
// Only hide a returned question when the request explicitly supplies its answer.
function requestText(prompt: string): string {
  return prompt.split(/\b(?:this|the following|provided)\s+(?:source|text|content|code|report|document|passage|excerpt)\s*:|\n\s*(?:(?:source|text|content|code|report|document|passage|excerpt)\s*:|```|>)/i)[0]!
    .replace(/```[\s\S]*?(?:```|$)/g, " ")
    .replace(/"[^"\n]*"|“[^”\n]*”|`[^`\n]*`|(?<!\w)'[^'\n]*'(?!\w)/g, " ")
    .normalize("NFKC").toLowerCase().replace(/\s+/g, " ").trim();
}

function explicitChoice(text: string, patterns: RegExp[]): boolean {
  // A negation, question or alternative can reverse otherwise clear evidence.
  if (/\b(?:not|don't|don’t|do not|avoid|instead|either|or)\b|\?/.test(text)) return false;
  return patterns.filter((pattern) => pattern.test(text)).length === 1;
}

const programmingLanguages = "python|javascript|typescript|java|ruby|rust|go|swift|kotlin|c\\+\\+|c#";
const translationLanguages = "english|spanish|french|german|italian|portuguese|chinese|japanese|korean|arabic|hindi|russian";

function hasTargetLanguage(text: string, names: string, programming: boolean): boolean {
  const languages = names.split("|");
  const mentioned = languages.filter((name) => new RegExp(`\\b(?:${name})(?=\\W|$)`, "i").test(text));
  if (programming) {
    return mentioned.length === 1 && explicitChoice(text, [new RegExp(
      `\\b(?:use|using|in)\\s+(?:${names})(?=\\W|$)|\\b(?:${names})\\s+(?:code|function|script|program|tests?|class|app)\\b`, "i")]);
  }
  // The source language may also be named; only the explicit target matters.
  return explicitChoice(text, [new RegExp(`\\btranslat\\w*\\b[^.!?]*\\b(?:into|to)\\s+(?:${names})\\b`, "i")]);
}

function hasReferenceContent(question: string, prompt: string): boolean {
  const target = question.match(/^which\s+(file|document|report|text|code|paragraph|draft)\b/i)?.[1];
  if (!target) return false;
  // Require a direct instruction, not a reference embedded in quoted source text.
  const match = prompt.trim().match(new RegExp(`^(?:please[, ]+)*(?:summarize|review|explain|rewrite|shorten|translate|fix|check|test)\\s+(?:this|the following|provided)\\s+${target}\\s*:\\s*([\\s\\S]+)$`, "i"));
  if (!match) return false;
  const content = match[1]!.replace(/```(?:[\w+-]+)?\s*|```/g, "").trim();
  return Boolean(content) && !/^(?:tbd|todo|none|n\/a|\.{3}|\[.*\]|<.*>)$/i.test(content);
}

export function questionNeedsAnswer(question: string, prompt: string): boolean {
  if (!prompt.trim()) return true;
  const questionText = question.toLowerCase().replace(/\s+/g, " ").trim();
  const text = requestText(prompt);

  if (/\b(?:kind|type) of project\b/.test(questionText)) {
    if (/\b(?:and|also)\b/.test(questionText)) return true;
    return !explicitChoice(text, [
      /\b(?:school|class|science) project\b|\bproject for (?:school|class)\b/,
      /\bwork project\b|\bproject for work\b/,
      /\bpersonal project\b/,
      /\b(?:software|coding|programming) project\b/,
      /\bresearch project\b/,
    ]);
  }
  if (/\bprogramming language\b/.test(questionText)) {
    if (/\b(?:and|also)\b|\//.test(questionText)) return true;
    return !hasTargetLanguage(text, programmingLanguages, true);
  }
  if (/translat.*\blanguage\b|\blanguage\b.*translat/.test(questionText)) {
    if (/\b(?:and|also)\b|\//.test(questionText)) return true;
    return !hasTargetLanguage(text, translationLanguages, false);
  }

  const interpretations: Array<[RegExp, RegExp[]]> = [
    [/^should i write tests,? or run it/, [/\bwrite\b[^.!?]*\b(?:unit |integration |automated )?tests\b/, /\brun\b[^.!?]*\btests?\b/]],
    [/^clean it how:/, [/\bremov(?:e|ing)\b[^.!?]*\bduplicates?\b/, /\bfix(?:ing)?\b[^.!?]*\bformatting\b/, /\b(?:drop(?:ping)?|remov(?:e|ing))\b[^.!?]*\bmissing values\b/]],
    [/^update it how:/, [/\bchange\b[^.!?]*\bcontent\b/, /\bupgrade\b[^.!?]*\bversion\b/]],
    [/^check it for what:/, [/\bcheck\b[^.!?]*\berrors?\b/, /\bcheck\b[^.!?]*\bstyle\b/, /\bcheck\b[^.!?]*\bwhether it works\b/]],
    [/^handle it how:/, [/\b(?:catch and log|log the error)\b/, /\bretry\b/, /\bshow\b[^.!?]*\berror\b/]],
    [/^should i review it, explain it, or fix it/, [/\breview\b/, /\bexplain\b/, /\bfix\b/]],
  ];
  const interpretation = interpretations.find(([pattern]) => pattern.test(questionText));
  if (interpretation) {
    // Without target resolution, an action elsewhere in a multi-instruction
    // request is not evidence for the particular item this question is about.
    if (/[.!;]\s+\S|\b(?:and|then|also)\b/.test(text) || /\n/.test(prompt)
      || !/^(?:please[, ]+)*(?:write|run|clean|remove|fix|drop|update|change|upgrade|check|handle|catch|log|retry|show|review|explain)\b/.test(text)) return true;
    return !explicitChoice(text, interpretation[1]);
  }
  return !hasReferenceContent(questionText, prompt);
}

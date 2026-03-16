#!/usr/bin/env node
import 'dotenv/config';
import fs from 'node:fs/promises';
import path from 'node:path';

const DEFAULTS = {
  provider: process.env.RESUME_LLM_PROVIDER || '',
  openaiModel: process.env.OPENAI_MODEL || 'gpt-4.1-mini',
  anthropicModel: process.env.ANTHROPIC_MODEL || 'claude-3-5-haiku-latest',
  geminiModel: process.env.GEMINI_MODEL || 'gemini-2.5-flash',
  maxTokens: 2500,
};

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i];
    if (!token.startsWith('--')) continue;
    const key = token.slice(2);
    const next = argv[i + 1];
    if (!next || next.startsWith('--')) {
      args[key] = true;
      continue;
    }
    args[key] = next;
    i += 1;
  }
  return args;
}

function usage() {
  return `
Usage:
  npm run resume:tailor -- --job <path> --ledger <path> [options]

Required:
  --job <path>            Path to plain-text or markdown job description
  --ledger <path>         Path to resume evidence ledger JSON

Optional:
  --provider <name>       openai | anthropic | gemini (auto-detected if omitted)
  --out-dir <path>        Output directory (default: resume/out)
  --company <text>        Used for output folder naming
  --role <text>           Used for output folder naming
  --dry-run               Render prompts and exit without network calls
  --fail-on-issues        Exit code 2 when verifier finds unsupported claims

Examples:
  npm run resume:tailor -- --job resume/job-description.example.txt --ledger resume/ledger.example.json --dry-run
  npm run resume:tailor -- --job ./input/jd.txt --ledger ./resume/ledger.json --company "Acme" --role "Senior PM"
`;
}

function sanitizeForFileName(input) {
  return String(input || '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 80);
}

function nowStamp() {
  const d = new Date();
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}`;
}

function detectProvider(cliProvider) {
  const candidate = (cliProvider || DEFAULTS.provider || '').toLowerCase();
  if (candidate) return candidate;
  if (process.env.OPENAI_API_KEY) return 'openai';
  if (process.env.ANTHROPIC_API_KEY) return 'anthropic';
  if (process.env.GEMINI_API_KEY) return 'gemini';
  throw new Error(
    'No LLM provider configured. Set --provider or one of OPENAI_API_KEY / ANTHROPIC_API_KEY / GEMINI_API_KEY.'
  );
}

function extractJsonText(raw) {
  const trimmed = raw.trim();
  if (trimmed.startsWith('{') && trimmed.endsWith('}')) return trimmed;

  const fenced = trimmed.match(/```json\s*([\s\S]*?)```/i);
  if (fenced?.[1]) return fenced[1].trim();

  const first = trimmed.indexOf('{');
  const last = trimmed.lastIndexOf('}');
  if (first >= 0 && last > first) return trimmed.slice(first, last + 1);

  throw new Error(`Could not find JSON object in model output:\n${raw.slice(0, 500)}`);
}

function safeJsonParse(raw, label) {
  const jsonText = extractJsonText(raw);
  try {
    return JSON.parse(jsonText);
  } catch (error) {
    throw new Error(`Invalid JSON from ${label}: ${error.message}\nRaw:\n${raw.slice(0, 1200)}`);
  }
}

async function callOpenAI({ system, user, maxTokens }) {
  const apiKey = process.env.OPENAI_API_KEY;
  if (!apiKey) throw new Error('OPENAI_API_KEY is not configured');

  const response = await fetch('https://api.openai.com/v1/chat/completions', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${apiKey}`,
    },
    body: JSON.stringify({
      model: DEFAULTS.openaiModel,
      temperature: 0.1,
      response_format: { type: 'json_object' },
      messages: [
        { role: 'system', content: system },
        { role: 'user', content: user },
      ],
      max_tokens: maxTokens,
    }),
  });

  const text = await response.text();
  if (!response.ok) throw new Error(`OpenAI request failed (${response.status}): ${text || 'Unknown error'}`);

  const payload = JSON.parse(text);
  return payload?.choices?.[0]?.message?.content || '';
}

async function callAnthropic({ system, user, maxTokens }) {
  const apiKey = process.env.ANTHROPIC_API_KEY;
  if (!apiKey) throw new Error('ANTHROPIC_API_KEY is not configured');

  const response = await fetch('https://api.anthropic.com/v1/messages', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'x-api-key': apiKey,
      'anthropic-version': '2023-06-01',
    },
    body: JSON.stringify({
      model: DEFAULTS.anthropicModel,
      temperature: 0.1,
      max_tokens: maxTokens,
      system,
      messages: [{ role: 'user', content: user }],
    }),
  });

  const text = await response.text();
  if (!response.ok) throw new Error(`Anthropic request failed (${response.status}): ${text || 'Unknown error'}`);

  const payload = JSON.parse(text);
  return (payload.content || [])
    .filter((block) => block.type === 'text')
    .map((block) => block.text)
    .join('\n');
}

async function callGemini({ system, user, maxTokens }) {
  const apiKey = process.env.GEMINI_API_KEY;
  if (!apiKey) throw new Error('GEMINI_API_KEY is not configured');

  const url = `https://generativelanguage.googleapis.com/v1beta/models/${encodeURIComponent(DEFAULTS.geminiModel)}:generateContent?key=${encodeURIComponent(apiKey)}`;
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      systemInstruction: { parts: [{ text: system }] },
      generationConfig: {
        temperature: 0.1,
        maxOutputTokens: maxTokens,
        responseMimeType: 'application/json',
      },
      contents: [{ role: 'user', parts: [{ text: user }] }],
    }),
  });

  const text = await response.text();
  if (!response.ok) throw new Error(`Gemini request failed (${response.status}): ${text || 'Unknown error'}`);

  const payload = JSON.parse(text);
  const parts = payload?.candidates?.[0]?.content?.parts || [];
  return parts.map((part) => part.text || '').join('\n');
}

async function callProvider(provider, prompt) {
  if (provider === 'openai') return callOpenAI(prompt);
  if (provider === 'anthropic') return callAnthropic(prompt);
  if (provider === 'gemini') return callGemini(prompt);
  throw new Error(`Unsupported provider "${provider}". Use openai, anthropic, or gemini.`);
}

function validateLedger(ledger) {
  if (!ledger || typeof ledger !== 'object') {
    throw new Error('Ledger must be a JSON object.');
  }
  if (!Array.isArray(ledger.facts) || ledger.facts.length === 0) {
    throw new Error('Ledger must include a non-empty "facts" array.');
  }
  const invalidFact = ledger.facts.find((fact) => !fact?.id || !fact?.statement);
  if (invalidFact) {
    throw new Error('Each ledger fact requires "id" and "statement".');
  }
}

function buildGeneratorPrompt({ ledger, jobDescription }) {
  const system = [
    'You write ATS-friendly resumes with strict factual integrity.',
    'Non-negotiable rules:',
    '1) Use only facts explicitly present in FACT_LEDGER.',
    '2) Never invent, infer, or exaggerate skills, scope, or outcomes.',
    '3) Every resume bullet must map to one or more fact IDs.',
    '4) If a job requirement is not supported, omit it or note it as a gap.',
    '5) Output valid JSON only.',
  ].join('\n');

  const user = [
    'Return this exact JSON schema:',
    '{',
    '  "resume_markdown": "string",',
    '  "claims": [',
    '    { "claim": "string", "evidence_ids": ["E1","E2"] }',
    '  ],',
    '  "missing_requirements": ["string"]',
    '}',
    '',
    'FACT_LEDGER:',
    JSON.stringify(ledger, null, 2),
    '',
    'JOB_DESCRIPTION:',
    jobDescription,
  ].join('\n');

  return { system, user };
}

function buildVerifierPrompt({ ledger, jobDescription, draft }) {
  const system = [
    'You are a strict resume auditor.',
    'Goal: detect unsupported or inflated claims.',
    'Rules:',
    '1) A claim is unsupported unless directly grounded in one or more fact IDs from FACT_LEDGER.',
    '2) Flag inflated language that overstates evidence.',
    '3) Produce corrected resume text that removes unsupported claims.',
    '4) Output valid JSON only.',
  ].join('\n');

  const user = [
    'Return this exact JSON schema:',
    '{',
    '  "approved": true,',
    '  "issues": [',
    '    {',
    '      "claim": "string",',
    '      "reason": "string",',
    '      "suggested_fix": "string",',
    '      "severity": "high|medium|low"',
    '    }',
    '  ],',
    '  "corrected_resume_markdown": "string"',
    '}',
    '',
    'FACT_LEDGER:',
    JSON.stringify(ledger, null, 2),
    '',
    'JOB_DESCRIPTION:',
    jobDescription,
    '',
    'DRAFT_OUTPUT:',
    JSON.stringify(draft, null, 2),
  ].join('\n');

  return { system, user };
}

async function writeJson(filePath, value) {
  await fs.writeFile(filePath, `${JSON.stringify(value, null, 2)}\n`, 'utf8');
}

async function main() {
  const args = parseArgs(process.argv.slice(2));

  if (args.help || args.h || !args.job || !args.ledger) {
    process.stdout.write(usage());
    process.exit(args.help || args.h ? 0 : 1);
  }

  const failOnIssues = Boolean(args['fail-on-issues']);
  const dryRun = Boolean(args['dry-run']);
  const outRoot = path.resolve(process.cwd(), args['out-dir'] || 'resume/out');

  const [ledgerRaw, jobDescription] = await Promise.all([
    fs.readFile(path.resolve(process.cwd(), args.ledger), 'utf8'),
    fs.readFile(path.resolve(process.cwd(), args.job), 'utf8'),
  ]);

  const ledger = JSON.parse(ledgerRaw);
  validateLedger(ledger);

  const folderParts = [
    sanitizeForFileName(args.company || ledger?.candidate?.targetCompany || ''),
    sanitizeForFileName(args.role || ledger?.candidate?.targetRole || ''),
    nowStamp(),
  ].filter(Boolean);
  const outDir = path.join(outRoot, folderParts.join('-') || `run-${nowStamp()}`);
  await fs.mkdir(outDir, { recursive: true });

  const generatorPrompt = buildGeneratorPrompt({ ledger, jobDescription });
  const verifierPrompt = buildVerifierPrompt({
    ledger,
    jobDescription,
    draft: { pending: true },
  });

  if (dryRun) {
    await Promise.all([
      fs.writeFile(path.join(outDir, 'prompt-generate.txt'), `${generatorPrompt.system}\n\n${generatorPrompt.user}\n`, 'utf8'),
      fs.writeFile(path.join(outDir, 'prompt-verify.txt'), `${verifierPrompt.system}\n\n${verifierPrompt.user}\n`, 'utf8'),
      fs.writeFile(path.join(outDir, 'job-description.txt'), jobDescription, 'utf8'),
      writeJson(path.join(outDir, 'ledger.json'), ledger),
    ]);
    process.stdout.write(`Dry run complete.\nPrompts written to: ${outDir}\n`);
    return;
  }

  const provider = detectProvider(args.provider);
  process.stdout.write(`Provider: ${provider}\n`);
  process.stdout.write('Generating tailored resume...\n');
  const generationRaw = await callProvider(provider, {
    ...generatorPrompt,
    maxTokens: DEFAULTS.maxTokens,
  });
  const generation = safeJsonParse(generationRaw, 'generator');

  const verifyPrompt = buildVerifierPrompt({
    ledger,
    jobDescription,
    draft: generation,
  });
  process.stdout.write('Verifying claims...\n');
  const verificationRaw = await callProvider(provider, {
    ...verifyPrompt,
    maxTokens: DEFAULTS.maxTokens,
  });
  const verification = safeJsonParse(verificationRaw, 'verifier');

  const approved = Boolean(verification.approved);
  const issues = Array.isArray(verification.issues) ? verification.issues : [];
  const finalResume = verification.corrected_resume_markdown || generation.resume_markdown || '';

  await Promise.all([
    fs.writeFile(path.join(outDir, 'resume.generated.md'), `${generation.resume_markdown || ''}\n`, 'utf8'),
    fs.writeFile(path.join(outDir, 'resume.final.md'), `${finalResume}\n`, 'utf8'),
    fs.writeFile(path.join(outDir, 'job-description.txt'), jobDescription, 'utf8'),
    writeJson(path.join(outDir, 'ledger.json'), ledger),
    writeJson(path.join(outDir, 'generation.json'), generation),
    writeJson(path.join(outDir, 'verification.json'), verification),
    fs.writeFile(
      path.join(outDir, 'summary.txt'),
      [
        `approved=${approved}`,
        `issues=${issues.length}`,
        `provider=${provider}`,
        `output_dir=${outDir}`,
      ].join('\n') + '\n',
      'utf8'
    ),
  ]);

  process.stdout.write(`Done.\n`);
  process.stdout.write(`Final resume: ${path.join(outDir, 'resume.final.md')}\n`);
  process.stdout.write(`Verification issues: ${issues.length}\n`);

  if (!approved && failOnIssues) {
    process.exit(2);
  }
}

main().catch((error) => {
  process.stderr.write(`resume-tailor failed: ${error.message}\n`);
  process.exit(1);
});

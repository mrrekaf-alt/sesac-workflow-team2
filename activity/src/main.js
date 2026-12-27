import { DiscordSDK } from "@discord/embedded-app-sdk";
import "./style.css";

const app = document.querySelector("#app");
const clientId = document.querySelector('meta[name="discord-client-id"]').content;
const LEGAL_DOCUMENTS = "https://github.com/mrrekaf-alt/sesac-workflow-team2/blob/833d820d2f50718eba7a0d39253faf77571657b2/docs/";
let sdk;
let accessToken = "";
let profile = null;
let selectedPolicy = null;
let followups = [];
let busy = false;
let viewRevision = 0;
let requestController = null;
const previewMode = new URLSearchParams(window.location.search).get("preview") === "1";

function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
}

function errorScreen(message) {
  app.replaceChildren();
  const card = node("section", undefined, "card error");
  card.append(node("span", "연결 확인", "eyebrow"));
  card.append(node("h1", "챗봇을 열지 못했어요"));
  card.append(node("p", message));
  app.append(card);
}

async function connect() {
  if (previewMode) {
    showProfile();
    return;
  }
  sdk = new DiscordSDK(clientId);
  await sdk.ready();
  const { code } = await sdk.commands.authorize({
    client_id: clientId,
    response_type: "code",
    state: crypto.randomUUID(),
    prompt: "none",
    scope: ["identify", "applications.commands"],
  });
  const response = await fetch("/api/token", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code }),
  });
  if (!response.ok) throw new Error("Discord 사용자 인증에 실패했어요. Activity 설정을 확인해 주세요.");
  ({ access_token: accessToken } = await response.json());
  const auth = await sdk.commands.authenticate({ access_token: accessToken });
  if (!auth?.user?.id) throw new Error("Discord 사용자 정보를 확인하지 못했어요.");
  showProfile();
}

function showProfile() {
  viewRevision += 1;
  requestController?.abort();
  busy = false;
  followups = [];
  selectedPolicy = null;
  app.replaceChildren();
  const card = node("section", undefined, "card profile-card");
  const profileBrand = node("div", undefined, "profile-brand");
  const profileIcon = document.createElement("img");
  profileIcon.className = "profile-avatar";
  profileIcon.src = "/youthbot.png";
  profileIcon.alt = "청년봇 그림";
  const profileBrandText = node("div", undefined, "profile-brand-text");
  profileBrandText.append(node("strong", "청년 지원 챗봇"), node("small", "청년봇이 맞춤 정보를 찾아드려요"));
  profileBrand.append(profileIcon, profileBrandText);
  card.append(profileBrand);
  card.append(node("span", "YOUTH SUPPORT · 맞춤 정보", "eyebrow"));
  card.append(node("h1", "나에게 맞는 지원을 찾아볼까요?"));
  card.append(node("p", "추천에 필요한 조건만 입력해 주세요. 입력한 조건과 질문은 정책 검색·답변을 위해 서버와 AI 서비스로 전송돼요.", "intro"));
  const form = node("form", undefined, "profile-form");
  const age = field("만 나이", "age", "number", "예: 26");
  age.input.min = "0";
  age.input.max = "120";
  age.input.required = true;
  age.input.inputMode = "numeric";
  form.append(age.wrap);
  const region = field("거주 지역", "region", "text", "예: 서울 마포구");
  region.input.maxLength = 32;
  region.input.required = true;
  form.append(region.wrap);
  form.append(selectField("취업 상태", "employment", ["미입력", "미취업", "재직", "자영업", "기타"]));
  form.append(selectField("관심 분야", "interest", ["전체", "지원금", "취업", "주거", "복지"]));
  const submit = node("button", "내 조건으로 지원 찾기", "primary");
  submit.type = "submit";
  form.append(submit);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    profile = {
      age: Number(age.input.value),
      region: region.input.value.trim(),
      employment: form.elements.employment.value,
      interest: form.elements.interest.value,
    };
    showChat();
    await ask("내 조건에 맞는 정책을 추천해 주세요.", "recommend");
  });
  card.append(form);
  card.append(node("p", "개인 식별 정보나 민감한 정보를 입력하지 마세요.", "privacy"));
  const legal = node("p", undefined, "privacy");
  const legalStatus = node("span");
  legalStatus.setAttribute("role", "status");
  for (const [label, file] of [["이용약관", "terms.md"], ["개인정보처리방침", "privacy.md"]]) {
    const link = node("a", label);
    link.href = `${LEGAL_DOCUMENTS}${file}`;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.addEventListener("click", async (event) => {
      if (!sdk) return;
      event.preventDefault();
      legalStatus.textContent = "";
      try {
        await sdk.commands.openExternalLink({ url: link.href });
      } catch {
        legalStatus.textContent = "문서를 열지 못했어요. Discord 앱 프로필의 약관·처리방침 링크에서 확인해 주세요.";
      }
    });
    legal.append(link, " ");
  }
  legal.append(legalStatus);
  card.append(legal);
  app.append(card);
}

function field(label, name, type, placeholder) {
  const wrap = node("label", undefined, "field");
  wrap.append(node("span", label));
  const input = document.createElement("input");
  input.name = name;
  input.type = type;
  input.placeholder = placeholder;
  wrap.append(input);
  return { wrap, input };
}

function selectField(label, name, options) {
  const wrap = node("label", undefined, "field");
  wrap.append(node("span", label));
  const select = document.createElement("select");
  select.name = name;
  for (const option of options) select.append(new Option(option, option));
  wrap.append(select);
  return wrap;
}

function showChat() {
  app.replaceChildren();
  const shell = node("section", undefined, "chat-shell");
  const header = node("header", undefined, "chat-header");
  const botIcon = document.createElement("img");
  botIcon.className = "mark";
  botIcon.src = "/youthbot.png";
  botIcon.alt = "청년봇 그림";
  header.append(botIcon);
  const title = node("div", undefined, "title");
  title.append(node("strong", "청년 지원 챗봇"), node("small", "공식 정책 자료를 찾아드려요"));
  header.append(title);
  if (previewMode) header.append(node("span", "LOCAL PREVIEW · 가상 예시", "preview-badge"));
  const edit = node("button", "조건 수정", "subtle");
  edit.type = "button";
  edit.addEventListener("click", showProfile);
  header.append(edit);
  const messages = node("div", undefined, "messages");
  messages.id = "messages";
  shell.append(header, messages);
  const form = node("form", undefined, "composer");
  const input = document.createElement("input");
  input.name = "question";
  input.placeholder = "질문 또는 선택 번호 1, 2, 3을 입력하세요";
  input.maxLength = 500;
  input.autocomplete = "off";
  input.setAttribute("aria-label", "질문");
  const submit = node("button", "보내기", "primary send");
  submit.type = "submit";
  form.append(input, submit);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question || busy) return;
    input.value = "";
    const choice = /^([123])(?:번)?$/.exec(question);
    if (choice) {
      chooseFollowup(Number(choice[1]) - 1);
      return;
    }
    addMessage(question, true);
    const action = /추천|찾아|맞는 지원/.test(question) ? "recommend" : "question";
    await ask(question, action, action === "question" ? selectedPolicy : null);
  });
  shell.append(form);
  app.append(shell);
  addMessage(`현재 조건: 만 ${profile.age}세 · ${profile.region} · ${profile.employment} · ${profile.interest}`);
}

function addMessage(text, isUser = false) {
  const messages = document.querySelector("#messages");
  if (!messages) return;
  const item = node("article", undefined, isUser ? "message user" : "message");
  item.append(node("p", text));
  messages.append(item);
  messages.scrollTop = messages.scrollHeight;
}

async function ask(question, action, policy = null) {
  if (busy) return;
  if (action === "recommend") selectedPolicy = null;
  const revision = viewRevision;
  const controller = new AbortController();
  requestController = controller;
  followups = [];
  for (const options of document.querySelectorAll('.followup-options[data-current="true"]')) {
    delete options.dataset.current;
    for (const button of options.querySelectorAll("button")) button.disabled = true;
  }
  setBusy(true);
  const payload = {
    action,
    question,
    user_profile: profile,
    policy_id: policy?.policy_id ?? null,
    source: policy?.source ?? null,
  };
  const pending = node("article", "정책 자료를 확인하고 있어요…", "message pending");
  document.querySelector("#messages")?.append(pending);
  try {
    let result;
    if (previewMode) {
      await new Promise((resolve) => setTimeout(resolve, 350));
      result = previewAnswer(question, action, policy);
      result.followups = [
        `‘${result.policies[0].title}’의 지원 대상은 누구인가요?`,
        `‘${result.policies[0].title}’은 어디에서 어떻게 신청하나요?`,
        `‘${result.policies[0].title}’ 신청에 필요한 구비서류는 무엇인가요?`,
      ].map((question) => ({ question, policy_id: result.policies[0].policy_id }));
    } else {
      const response = await fetch("/api/chat", {
        method: "POST",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${accessToken}`,
        },
        body: JSON.stringify(payload),
      });
      result = response.headers.get("content-type")?.includes("application/json")
        ? await response.json() : { message: await response.text() };
      if (!response.ok) throw new Error(result.message || result.text || "정책 정보를 조회하지 못했어요.");
    }
    if (revision !== viewRevision) return;
    pending.remove();
    addMessage(result.answer || "답변을 찾지 못했어요.");
    if (result.status === "success" && result.policies?.length === 1) selectedPolicy = result.policies[0];
    for (const policyResult of result.policies || []) addPolicy(policyResult);
    if (result.visited_nodes?.length || result.used_tools?.length) {
      addMessage(`확인 과정: ${(result.visited_nodes || []).join(" → ")}\n호출 도구: ${(result.used_tools || []).join(", ") || "없음"}`);
    }
    if ((result.status === "empty" || result.status === "need_input") && action === "recommend") {
      addMessage("조건을 고쳐 다시 찾아볼 수 있어요.");
    }
    if (result.status === "success" || previewMode) addFollowups(result.followups || [], result.policies || []);
  } catch (error) {
    pending.remove();
    if (error.name !== "AbortError" && revision === viewRevision) {
      addMessage(error.message || "정책 정보를 조회하는 중 문제가 생겼어요.");
    }
  } finally {
    if (revision === viewRevision) {
      setBusy(false);
      document.querySelector("#messages")?.lastElementChild?.scrollIntoView({ block: "nearest" });
    }
    if (requestController === controller) requestController = null;
  }
}

function setBusy(value) {
  busy = value;
  for (const button of document.querySelectorAll('.composer button, .policy button, .followup-options[data-current="true"] button')) {
    button.disabled = value;
  }
}

function chooseFollowup(index) {
  if (busy) return;
  const choice = followups[index];
  if (!choice) {
    addMessage("최근 답변 아래에 표시된 질문 번호를 선택해 주세요.");
    return;
  }
  selectedPolicy = choice.policy;
  addMessage(`${index + 1}번. ${choice.question}`, true);
  ask(choice.question, "question", choice.policy);
}

function addFollowups(choices, policies) {
  followups = choices.slice(0, 3).flatMap((choice) => {
    const policy = policies.find((item) => item.policy_id === choice.policy_id);
    return policy ? [{ question: choice.question, policy }] : [];
  });
  if (!followups.length) return;
  const options = node("section", undefined, "followup-options");
  options.dataset.current = "true";
  options.setAttribute("aria-label", "추천 후속 질문");
  options.append(node("h2", "이어서 무엇이 궁금하세요?"));
  options.append(node("p", "질문을 누르거나 1, 2, 3을 입력하세요.", "followup-hint"));
  followups.forEach((choice, index) => {
    const button = node("button", undefined, "followup-choice");
    button.type = "button";
    button.disabled = busy;
    button.append(node("span", `${index + 1}번`, "choice-number"), node("span", choice.question));
    button.addEventListener("click", () => chooseFollowup(index));
    options.append(button);
  });
  document.querySelector("#messages")?.append(options);
}

function previewAnswer(question, action, policy) {
  const sample = policy || {
    policy_id: "preview-youth-001",
    title: "청년 지원 정책 예시",
    source: "시연용 가상 데이터",
    reason: `${profile.region} 거주, 만 ${profile.age}세, 취업 상태 ${profile.employment} 조건으로 확인한 예시예요.`,
    additional_check: "소득과 가구 조건은 공식 공고에서 추가 확인이 필요해요.",
    benefit: "지원 내용 예시 · 실제 정책 정보가 아닙니다.",
    eligibility: "대상 조건 예시 · 실제 정책 정보가 아닙니다.",
    documents: "구비서류 예시 · 실제 정책 정보가 아닙니다.",
    application: "신청 절차 예시 · 실제 정책 정보가 아닙니다.",
    deadline: "일정 확인 필요",
    collected_at: "",
  };
  if (action === "detail") {
    return {
      answer: `${sample.title} 상세 보기\n지원 내용: ${sample.benefit}\n지원 대상: ${sample.eligibility}\n구비서류: ${sample.documents}\n신청 방법: ${sample.application}\n\n이 화면은 UI 확인용 가상 예시입니다. 실제 자격과 신청 일정은 공식 출처에서 확인해 주세요.`,
      policies: [sample],
      visited_nodes: ["근거 검색", "답변·안내"],
      used_tools: ["문서 검색"],
    };
  }
  return {
    answer: `${question}\n\n입력하신 조건을 바탕으로 화면 흐름을 보여 주는 가상 추천입니다. 실제 정책 자료를 조회한 결과가 아닙니다.`,
    policies: [sample],
    visited_nodes: ["질문 분류", "조건 비교", "근거 검색", "답변·안내"],
    used_tools: ["match_policies", "문서 검색"],
  };
}

function addPolicy(policy) {
  const card = node("article", undefined, "policy");
  card.append(node("h2", policy.title));
  card.append(node("p", policy.reason || policy.benefit || "공식 자료를 확인해 주세요."));
  if (policy.eligibility) card.append(node("p", `지원 대상 · ${policy.eligibility}`));
  if (policy.additional_check) card.append(node("p", `추가 확인 · ${policy.additional_check}`));
  if (policy.deadline) card.append(node("p", `신청 기간 · ${policy.deadline}`));
  card.append(node("small", `${policy.source || "출처 정보"} · ${policy.policy_id}${policy.collected_at ? ` · 수집 ${policy.collected_at.slice(0, 10)}` : ""}`));
  if (policy.source_url) {
    const link = node("a", "공식 출처 보기");
    link.href = policy.source_url;
    link.target = "_blank";
    link.rel = "noreferrer";
    card.append(link);
  }
  const detail = node("button", "신청 방법과 상세 조건 보기", "subtle detail");
  detail.type = "button";
  detail.addEventListener("click", () => {
    selectedPolicy = policy;
    addMessage(`상세 조회 · ${policy.title}`, true);
    ask("지원 내용, 선정 기준, 구비서류와 신청 절차를 알려 주세요.", "detail", policy);
  });
  card.append(detail);
  document.querySelector("#messages")?.append(card);
}

connect().catch((error) => {
  errorScreen(error.message || "Discord Activity 연결을 다시 확인해 주세요.");
});

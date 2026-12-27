"""반환된 정책의 실제 항목에 근거한 선택형 후속 질문을 만든다."""

from schema import BotResponse, FollowupQuestion


def suggest_followups(response: BotResponse, previous_question: str = "") -> list[FollowupQuestion]:
    """성공한 정책 정보에서 답할 수 있는 서로 다른 질문을 최대 세 개 고른다."""
    if response.status != "success":
        return []
    topics = [
        ("eligibility", "의 지원 대상과 선정 기준은 무엇인가요?"),
        ("application", "은 어디에서 어떻게 신청하나요?"),
        ("documents", " 신청에 필요한 구비서류는 무엇인가요?"),
        ("benefit", "에서는 어떤 지원을 받을 수 있나요?"),
        ("deadline", "의 신청 기간은 언제인가요?"),
    ]
    groups: list[list[FollowupQuestion]] = []
    seen = set()
    for index, policy in enumerate(response.policies):
        if policy.policy_id in seen:
            continue
        seen.add(policy.policy_id)
        ordered = topics[index % len(topics):] + topics[:index % len(topics)]
        choices = []
        for field, suffix in ordered:
            value = getattr(policy, field).strip()
            if not value or value in {"확인 필요", "미확인", "정보 없음", "일정 확인 필요", "접수 상태 미확인"}:
                continue
            choices.append(FollowupQuestion(
                question=f"‘{policy.title}’{suffix}", policy_id=policy.policy_id, source=policy.source))
        choices.sort(key=lambda choice: choice.question == previous_question)
        groups.append(choices)
    followups = []
    for offset in range(len(topics)):
        for choices in groups:
            if offset < len(choices):
                followups.append(choices[offset])
                if len(followups) == 3:
                    return followups
    return followups

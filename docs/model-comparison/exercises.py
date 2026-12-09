import itertools, json, re, subprocess, sys, tempfile, time, urllib.request, os

# ---- exercise 1: logic puzzle (unique solution found by brute force)
def ok(p):  # p: tuple of people in seats 1..5
    pos = {x: i for i, x in enumerate(p)}
    return (pos["A"] not in (0, 4) and pos["B"] < pos["C"] and abs(pos["D"] - pos["E"]) == 1
            and abs(pos["C"] - pos["D"]) != 1 and pos["E"] in (0, 4) and pos["A"] == pos["B"] + 1 + 0 * 1 or False)
sols = [p for p in itertools.permutations("ABCDE") if ok(p)]
E1 = ("Five people A, B, C, D and E sit in a row of five seats numbered 1 to 5 (left to right). Facts:\n"
      "1. A is not in seat 1 or seat 5.\n2. B sits somewhere to the left of C (not necessarily next to C).\n"
      "3. D sits directly next to E.\n4. C does not sit directly next to D.\n5. E sits in seat 1 or seat 5.\n"
      "6. A sits directly to the right of B.\n"
      "Who sits in each seat? End your reply with a line of the form `ANSWER: XXXXX` listing the people from seat 1 to seat 5.")
def grade1(text):
    m = re.findall(r"ANSWER:\s*\**\s*([A-E][\s,\-]*[A-E][\s,\-]*[A-E][\s,\-]*[A-E][\s,\-]*[A-E])", text)
    got = re.sub(r"[^A-E]", "", m[-1]) if m else None
    return got == "".join(sols[0]) if len(sols) == 1 else None, got, "".join(sols[0]) if sols else None

# ---- exercise 3: counting (brute force)
want3 = sum(1 for n in range(1000, 10000) if len(set(str(n))) == 4 and sum(map(int, str(n))) == 20)
E3 = ("How many 4-digit numbers (from 1000 to 9999) have four DIFFERENT digits whose sum is exactly 20? "
      "Work carefully. End your reply with a line of the form `ANSWER: <integer>`.")
def grade3(text):
    m = re.findall(r"ANSWER:\s*\**\s*(\d+)", text)
    got = int(m[-1]) if m else None
    return got == want3, got, want3

# ---- exercise 2: coding with hidden tests
E2 = ("Write a Python function `merge_intervals(intervals)` that takes a list of closed integer intervals "
      "[start, end] (start <= end, possibly unsorted, possibly empty list, may contain duplicates and nested intervals) "
      "and returns the minimal sorted list of merged intervals as a list of [start, end] lists. Intervals that touch "
      "(for example [1,3] and [3,5]) or are adjacent integers (for example [1,3] and [4,6]) must be merged. "
      "Do not mutate the input. Reply with a single ```python code block containing only the function (and imports).")
TEST2 = '''
import random, copy
def ref(iv):
    pts=set()
    for a,b in iv: pts.update(range(a,b+1))
    out=[];s=sorted(pts)
    for x in s:
        if out and x==out[-1][1]+1: out[-1][1]=x
        else: out.append([x,x])
    return out
cases=[[],[[1,1]],[[1,3],[3,5]],[[1,3],[4,6]],[[5,6],[1,10]],[[2,3],[2,3]],[[-5,-1],[-2,4],[10,12]],[[8,9],[1,2],[3,4]]]
random.seed(1)
for _ in range(300):
    cases.append([[a,a+random.randint(0,6)] for a in (random.randint(-20,20) for _ in range(random.randint(0,8)))])
for c in cases:
    orig=copy.deepcopy(c)
    assert merge_intervals(c)==ref(c),(c,merge_intervals(c),ref(c))
    assert c==orig,"mutated input"
print("PASS")
'''
def grade2(text):
    blocks = re.findall(r"```(?:python)?\n(.*?)```", text, re.S)
    if not blocks: return False, "no code block", None
    with tempfile.TemporaryDirectory() as d:
        open(d + "/t.py", "w").write(blocks[-1] + "\n" + TEST2)
        try:
            r = subprocess.run([sys.executable, "-I", d + "/t.py"], capture_output=True, text=True, timeout=20, cwd=d)
        except subprocess.TimeoutExpired:
            return False, "timeout", None
        return r.stdout.strip() == "PASS", (r.stderr.strip().splitlines() or ["?"])[-1][:120] if r.returncode else "PASS", None

EX = [("logic puzzle", E1, grade1), ("coding: merge_intervals", E2, grade2), ("counting: distinct digits sum 20", E3, grade3)]

def ask(url, prompt, effort=None):
    body = {"messages": [{"role": "user", "content": prompt}], "max_tokens": 24000, "temperature": 1.0, "top_p": 0.95, "top_k": 20, "min_p": 0,
            "chat_template_kwargs": {"enable_thinking": True} if effort is None else {"enable_thinking": True, "reasoning_effort": effort}}
    t = time.time()
    req = urllib.request.Request(url + "/v1/chat/completions", json.dumps(body).encode(), {"Content-Type": "application/json"})
    r = json.load(urllib.request.urlopen(req, timeout=1800))
    m = r["choices"][0]["message"]
    return m.get("content") or "", len(m.get("reasoning_content") or ""), r["usage"]["completion_tokens"], time.time() - t

if __name__ == "__main__":
    url, label, runs = sys.argv[1], sys.argv[2], int(sys.argv[3])
    effort = sys.argv[4] if len(sys.argv) > 4 else None
    print("unique puzzle solutions:", sols, "| counting truth:", want3)
    res = []
    for name, prompt, grader in EX:
        for i in range(runs):
            text, rc, toks, secs = ask(url, prompt, effort)
            ok_, got, want = grader(text)
            res.append({"ex": name, "run": i + 1, "correct": ok_, "got": got, "want": want, "tokens": toks, "secs": round(secs, 1)})
            print(name, i + 1, ok_, got, want, toks, "tok", round(secs), "s", flush=True)
    json.dump(res, open("/tmp/iq/%s.json" % label, "w"), indent=1)

"""Which command a spoken sentence is, by fixed patterns. No model decides to do something.

The whole sentence must be a command. "Break it" is one; "did it break?", "what if you break it?"
and "break it down for me" are not. Whatever is not recognised returns None and has no effect.

Approving a fix is stricter and separate: see `approval`. No command in this list applies one.
"""

import re
from typing import Literal

Command = Literal[
    "discover",  # "find a hidden weakness"
    "stop_search",  # "stop looking"
    "run_weakness",  # "run it on the shop": breaks it with what the search has found
    "harmless",  # "what does harmless mean?"
    "investigate",
    "findings",  # "what did you find?", "why is it down?"
    "evidence",  # "prove it"
    "suspect",  # "is it the database?"; `suspect_in` says which one
    "options",  # "what can we do?"
    "repair",  # "fix it", "save the shop", "apply it": the next step, at most a read-back
    "as_before",  # "make it like the previous one"
    "recovery",  # "is it fixed?"
    "break",
    "break_part",  # only one service, which is not offered
    "pause",
    "resume",  # "go on", "next": also takes the next step, if that is only to look for the cause
    "reset",
    "restart",  # "restart the server": not offered, and not a reset
    "again",  # "can it break again?"
    "risk",  # "how risky is it?", "what does it cost?"
    "forecast",  # any other question about the future or about how strong the fix is
    "went_wrong",  # "what went wrong?"
    "trouble",  # "this is very bad", "it's already broken"
    "status",
    "next",  # "what now?", "help": how the shop is, and the one next step
    "help",  # "who are you?"
    "decline",  # "don't break it", "never mind"
]

# Politeness and filler words around a command, also as said in Indian English.
_LEAD = re.compile(
    r"(?:please|kindly|ok|okay|hey|hi|hello|so|now|just|right|alright|well|um+|uh+|er|and|then|yes"
    r"|yeah|yep|sure|blackbox|black box|actually|basically|simply|only|quickly|lets|let us"
    r"|go ahead and|go on and|go and|go(?= break| brake| crash)|do(?= break| brake| crash)"
    r"|can you|could you|would you|will you|can we|could we|(?:i|we) want(?: you)? to"
    r"|i would like(?: you)? to|id like(?: you)? to|i need you to"
    r"|(?:i think )?you (?:should|can|may)|no(?= wait| stop| pause)|do one thing|try to|try and"
    r"|tell (?:me|us)(?= what| how| is)"
    r"|sir|madam|bro|boss|yaar|arre|arey|acha|accha|haan|chalo|cool|great"
    r"|nice|perfect|fine|again|once more|next|finally|first|something) "
)
_TRAIL = re.compile(
    r" (?:please|now|right now|then|yaar|na|ji|sir|madam|bro|boss|for me|for us|for everyone"
    r"|for the judges|once|one time|again|once more|right away|immediately|quickly|fast|properly"
    r"|completely|totally|badly|hard|also|only|itself|blackbox|black box|ok|okay|thanks"
    r"|thank you|will you|can you|today|simply|from your side|and see|and watch|lets see"
    r"|and show (?:me|us)|karo|kar do|kijiye)$"
)

_THE = r"(?:(?:the|my|our|this|that|your|whole|entire|full|complete|actual|online|simulated) )*"
_PLACE = r"(?:shop|store|site|website|web site|app|system|simulation|service|services|servers?)"
_THING = (
    rf"{_THE}(?:it|this|that|{_PLACE}|every ?thing|some ?thing|any ?thing|things|thing|stuff|all)"
    rf"(?: (?:in|on|of) {_THE}{_PLACE})?"
)
# The whole run and not one server.
_WHOLE_NAMED = (
    rf"{_THE}(?:shop|store|simulation|demo|game|every ?thing|(?:whole|entire|full) thing)"
)
_WHOLE = rf"(?:{_WHOLE_NAMED}|it|this|that)"
_PART = (
    r"(?:payments?|orders?|redis|cache|data ?base|postgres|gateway|front door|auth|login"
    r"|notifications?|emails?)"
)
# "Brake" is how a recogniser may write "break".
_BREAK = (
    r"(?:break|brake|crash|destroy|wreck|smash|ruin|spoil|kill|damage|mess up|screw up|attack"
    r"|blow up|disrupt|trouble)"
)
_STORM = (
    r"(?:retry storm|storm|attack|outage|failures?|faults?|errors?|chaos|disaster|incident|crash"
    r"|breakdown|problems?|trouble)"
)
_WELL = (
    r"(?:healthy|ok|okay|fine|alright|all right|good|normal|stable|working|working fine"
    r"|working properly|working well|running|up|up and running|down|broken|breaking|crashed|dead"
    r"|alive|slow|failing|back|back up)"
)
# What people call the parts of the shop.
_NAMES = {
    "users": r"traffic|customers?|users?|load|rush",
    "gateway": r"gateway|front door",
    "auth": r"auth|log ?in|authentication",
    "orders": r"orders?",
    "payments": r"payments?",
    "notifications": r"notifications?|emails?|messages",
    "redis": r"redis|cache|cash",  # "cash" is how a recogniser may write "cache"
    "postgres": r"postgres|data ?base|db",
}
_NAME = f"(?:{'|'.join(_NAMES.values())})"
_SUSPECT = rf"(?:the |a |an |our )?{_NAME}(?: (?:service|server))?"
_FAULTY = (
    r"(?:the |a )?(?:problem|cause|reason|culprit|issue|root cause|at fault|guilty|to blame"
    r"|responsible|slow|down|broken|failing)"
)
_FIX = r"(?:fix(?:es)?|solutions?|options?|changes?|remed(?:y|ies))"
# "Week" is how a recogniser may write "weak".
_WEAK = (
    r"(?:(?:hidden |secret |dangerous |new )*(?:(?:weak|week)(?:ness(?:es)?| ?(?:spot|point)s?)"
    r"|combinations?))"
)
# "Find the problem" is about an incident, "find a hidden problem" is not.
_WEAKNESS = (
    rf"(?:(?:a|an|any|the|some|another|its|our|my) )?(?:more )?(?:{_WEAK}"
    r"|(?:hidden|secret) (?:problem|danger|risk|bug|issue|flaw)s?)"
)
_FOUND = rf"(?:it|this|that|them|these|those|(?:the|these|those|this|that) (?:{_WEAK}|problems?))"
_PEOPLE = rf"{_THE}(?:users?|customers?|people|(?:customer )?orders?|payments?|{_PLACE})"

_COMMANDS: list[tuple[Command, re.Pattern[str]]] = [
    (command, re.compile("|".join(f"(?:{pattern})" for pattern in patterns)))
    for command, patterns in (
        # These three come first: "run it on the shop" is also a way to say "go on".
        (
            "discover",
            (
                rf"(?:find|discover|look for|search for|hunt for|show me) (?:{_WEAKNESS})"
                rf"(?: (?:in|of|on) {_THING})?",
                rf"(?:is|are) there (?:{_WEAKNESS})(?: (?:in|of|on) {_THING})?",
                r"(?:search|look) again|start (?:the |a )?search(?:ing)?",
            ),
        ),
        (
            "stop_search",
            (
                r"(?:stop|cancel|end|quit|abort|pause) (?:the |this |your )?(?:search(?:ing)?"
                r"|looking|hunting|testing)(?: for .+)?",
            ),
        ),
        (
            "run_weakness",
            (
                rf"(?:run|try|test|show|put|do) {_FOUND} (?:on|in|with|against) {_THE}{_PLACE}",
                rf"try {_FOUND}(?: out)?|run (?:them|(?:the|that|this) {_WEAK})",
            ),
        ),
        (
            "harmless",
            (
                r"what (?:does|is|do you mean by|do you mean with) harmless(?: alone)?(?: mean)?",
                r"(?:how|why)(?: (?:is|are) (?:it|that|this|they|these|each(?: of them)?))? "
                r"harmless(?: alone)?",
            ),
        ),
        (
            "break",
            (
                rf"{_BREAK} {_THING}|break|brake|crash",
                rf"(?:break|brake) down {_THE}{_PLACE}",
                rf"(?:take|bring|knock) (?:down {_THING}|{_THING} down)",
                rf"(?:make|let) {_THING} (?:break|crash|fail|go down)",
                rf"(?:start|run|trigger|launch|begin|unleash|cause|create|simulate|inject|give me"
                rf"|show me|do) (?:(?:the|a|an|some) )?{_STORM}",
                r"(?:(?:isko|ise|shop|shop ko|dukaa?n ko) )?tod(?:h)? (?:do|de|dijiye)",
            ),
        ),
        ("break_part", (rf"{_BREAK} (?:only )?{_THE}{_PART}(?: (?:service|server|part))?",)),
        (
            "pause",
            (
                rf"(?:pause|freeze|hold|halt|stop)(?: {_THING}| {_THE}(?:clock|time))?",
                rf"stop breaking {_THING}",
                r"hold on|wait|(?:wait|hold on) (?:a|one) (?:minute|min|moment|sec|second|bit)",
                r"(?:a|one) (?:minute|min|moment|sec|second)",
            ),
        ),
        (
            "reset",
            (
                # It throws the whole run away. So only what cannot mean anything else is in this
                # list: "restart it" may be the server, "start again" may be "go on", and
                # "the beginning" may be a part of another sentence.
                rf"(?:reset|re set)(?: {_WHOLE})?|(?:restart|re start) {_WHOLE_NAMED}",
                rf"(?:start|begin) (?:{_WHOLE} )?(?:over|afresh|fresh)",
                r"from scratch|(?:start|begin) (?:over )?from (?:scratch|the (?:beginning|start))",
                r"go back to (?:the (?:beginning|start)|square one)",
                r"(?:start with|give me) a (?:new|fresh|clean) (?:shop|start|slate)"
                r"|make a fresh start",
            ),
        ),
        (
            "restart",
            (
                rf"(?:restart|re start|reboot)(?: (?:{_THING}|{_THE}{_PART}(?: (?:service"
                r"|server))?))?",
            ),
        ),
        ("risk", (rf"is (?:it|this|that|{_THE}fix)(?: really)? safe(?: or not)?",)),
        (
            "again",
            (
                rf"(?:can|could|will|would|may|might) (?:{_THING}|{_PEOPLE}|{_THE}{_STORM})"
                r" (?:still )?(?:break|brake|crash|fail|happen|go down|go wrong|come back|return)"
                r"(?: down)? (?:again|any ?more|another time)",
                rf"(?:does|will|would) (?:{_THING}|{_THE}fix) (?:hold|last|survive)(?: \w+){{0,3}}",
                rf"what (?:happens|if|would happen|will happen)(?: if)? (?:i|we|you|{_THING})"
                rf" {_BREAK}s?(?: {_THING})? again",
                r"is (?:it|the shop|this) (?:safe|fixed for good|fixed forever)(?: now)?",
            ),
        ),
        (
            "went_wrong",
            (
                rf"what (?:has |had |is |all )?(?:went|gone|going) wrong"
                rf"(?: (?:with|in|on|at) {_THING})?(?: here| there)?",
            ),
        ),
        (
            "resume",
            (
                r"(?:resume|continue|un ?pause|play|start|run)"
                rf"(?: {_THING}| {_THE}(?:clock|time))?",
                r"go on|go ahead|carry on|proceed|keep going|move on|next(?: (?:step|one|please))?"
                r"|(?:do|show me) the next (?:step|thing)|aage(?: badho| chalo)?",
            ),
        ),
        (
            "recovery",
            (
                rf"(?:is|are|was|has) (?:{_THING}|{_PEOPLE})(?: been)?(?: (?:all|now|really|already"
                r"|actually))* (?:fixed|recovered|better|solved|repaired)(?: or not| yet)?",
                rf"(?:did|has|have) (?:{_THING}|{_PEOPLE}|{_THE}fix)(?: (?:really|already))*"
                r" (?:work|worked|help|helped|recover|recovered|come back|heal|healed)"
                r"(?: or not| yet)?",
                r"(?:is|was) (?:the|that) fix working",
                r"how is the (?:fix|recovery)(?: (?:doing|going))?",
                r"theek ho gaya(?: kya)?|theek hua(?: kya)?",
            ),
        ),
        (
            "evidence",
            (
                r"prove (?:it|that|this)|(?:show me |what is |whats )?(?:the |your |any )?"
                r"(?:evidence|proof)",
                r"what (?:evidence|proof)(?: do you have| is there)?",
                r"how (?:do|can|did) you (?:know|prove)(?: (?:that|it|this))?",
                r"(?:are you|how) sure(?: (?:are you|about (?:that|it|this)))?|says who",
                r"what makes you (?:say|think)(?: (?:that|so))?",
            ),
        ),
        (
            "options",
            (
                r"what (?:can|could|should|do) we do(?: (?:about (?:it|this|that)|here))?",
                rf"(?:test|try|check)(?: out)? (?:(?:the|some|all|all the|your|possible) )?{_FIX}",
                rf"(?:what|which)(?: (?:is|are|were))?(?: the| your)?(?: best| tested| possible)?"
                rf" {_FIX}(?: (?:is|are|was) (?:the )?best| (?:did you (?:test|try)|do you have"
                r"|do we have|are there|would work|works?|worked))?",
                rf"what (?:is|would be) the best (?:way|thing)(?: to (?:do|(?:fix|solve|repair)"
                rf" {_THING}))?",
                rf"how (?:do|can|could|should|would) (?:we|you|i) (?:fix|solve|repair) {_THING}",
                r"what do you (?:suggest|recommend|propose)|any (?:ideas?|suggestions?|solutions?)",
            ),
        ),
        (
            "suspect",
            (
                rf"(?:is|was|could|isnt|wasnt) (?:it|this|that)(?: (?:be|just|really|maybe"
                rf"|because of|due to))* {_SUSPECT}(?: {_FAULTY})?(?: or not)?",
                rf"(?:is|was|could|isnt|wasnt) {_SUSPECT}(?: be)?(?: (?:really|just))?"
                rf" {_FAULTY}(?: or not)?",
                rf"did {_SUSPECT} (?:cause|do|start|break) {_THING}",
                rf"what about {_SUSPECT}|(?:should|can) (?:we|i|you) restart {_SUSPECT}",
                rf"(?:it is|its|maybe it is|maybe its|i think it is|i think its) {_SUSPECT}",
            ),
        ),
        (
            "findings",
            (
                r"what (?:did|have|do) you (?:find|found|see|learn|discover|know)(?: out)?"
                r"(?: so far)?",
                rf"(?:did|have) you (?:find|found) (?:anything|something|it|one|{_WEAKNESS})"
                r"(?: yet| so far)*",
                rf"what is (?:{_WEAKNESS})|(?:how is|is) the search(?: (?:going|done|over"
                r"|finished|ready))?",
                r"(?:so )?why|but why|tell me why|explain(?: (?:it|this|that))?(?: to me)?",
                rf"why (?:is|are|was|did|does) (?:{_THING}|{_PEOPLE})(?: (?:still|so|all|not))*"
                r" (?:down|broken|slow|failing|fail|failed|break|crash|crashed|go down|stay down"
                r"|working|healthy|happen|happening)",
                rf"what (?:caused|broke|started|keeps) {_THING}(?: down)?",
                rf"what (?:is|was) (?:the )?(?:root )?(?:cause|reason)(?: of {_THING})?",
                r"what (?:is|was) (?:the |your )?(?:findings?|results?|conclusion|diagnosis)",
                r"kyon|kyun|kya mila|kya pata chala",
            ),
        ),
        (
            "trouble",
            (
                rf"(?:{_THING}|{_PEOPLE})(?: (?:is|are|was|looks?|seems?|still|already|really|very"
                r"|so|too|quite|pretty|totally|completely|again|not|a|an))+"
                r" (?:bad|terrible|horrible|awful|worse|worst|down|broken|crashed|failing|dead"
                r"|slow|useless|annoying|unacceptable|mess|disaster|joke|working|good|ok|okay)",
                rf"nothing (?:is working|works)|something is (?:very )?wrong(?: with {_THING})?",
                rf"{_PEOPLE} (?:(?:are|is) (?:angry|leaving|complaining|unhappy|waiting|stuck)"
                r"|cannot (?:buy|order|pay)(?: anything)?)",
                r"(?:i|we) (?:are|am) losing (?:money|customers|orders)",
                rf"how many {_PEOPLE}(?: \w+){{0,3}} (?:failing|fail|failed|affected|succeeding"
                r"|succeed|going through|working)",
                r"(?:oh no|oh my god|omg|not good|no good|terrible|horrible|very bad|too bad|bad)",
                r"(?:bahut |bohot )?(?:kharab|bekar|bura)(?: (?:hai|ho gaya|ho gaya hai))?",
            ),
        ),
        (
            "status",
            (
                r"what(?:s| is| all is)(?: the)?(?: current)? (?:happening|going on|status"
                r"|situation|scene|state|condition|matter|problem|issue|wrong|up)"
                rf"(?: (?:with|of|in|to|at) {_THING})?(?: (?:here|there))?",
                rf"what (?:has )?happened(?: (?:to|with|in) {_THING})?(?: (?:here|there))?",
                rf"(?:is|are|was) (?:{_THING}|{_PEOPLE})"
                rf"(?: (?:all|still|currently|really|actually|already|back))* {_WELL}"
                r"(?: or not| yet| or what)?",
                rf"(?:did|has|have) (?:{_THING}|{_PEOPLE})(?: (?:just|really|already|actually))*"
                r" (?:break|broke|broken|crash|crashed|fail|failed|recover|recovered|go down"
                r"|gone down|come back|survive|survived)(?: or not| yet)?",
                rf"did (?:you|we|i) (?:{_BREAK}) {_THING}",
                rf"how(?:s| is| are) (?:{_THING}|{_PEOPLE}|we)"
                r"(?: (?:doing|looking|going|feeling|holding up))?",
                r"(?:(?:give|tell)(?: (?:me|us))? )?(?:(?:the|a|an|current) )*"
                r"(?:status|status report|status update|health|health check|situation|update)"
                rf"(?: of {_THING})?",
                rf"(?:{_THING}|{_PEOPLE})(?: (?:is|are))?(?: still)? {_WELL}(?: or not| or what)?",
                r"kya ho raha hai|kya hua|kya chal raha hai|kya status hai|sab theek hai(?: kya)?",
            ),
        ),
        (
            "decline",
            (
                r"no|no thanks|no thank you|nothing|never mind|nevermind|cancel|leave it"
                r"|stop (?:talking|speaking)|be quiet",
            ),
        ),
        (
            "help",
            (
                r"what(?: all)? (?:can|could|do) you(?: (?:can|all))? (?:do|say|ask)"
                r"(?: (?:here|all))?",
                r"what(?: all)?(?: things)? you can do(?: here)?",
                r"who are you|what are you|what(?:s| is) this|how (?:does|do) (?:this|it|you) work",
                r"(?:introduce|tell me about) yourself",
            ),
        ),
        (
            "next",
            (
                r"help(?: me)?|(?:and )?(?:what|now what) (?:now|next|then|else)|now what",
                r"what(?: is| comes) next|what is (?:the |my )?next step",
                r"what(?: all)? (?:can|could|should|do|must|shall) (?:i|we)(?: (?:can|all|have to"
                r"|need to))? (?:do|say|ask)(?: (?:here|all|next|now|then))*",
                r"what(?: are| is)?(?: (?:the|my|your|our))? (?:options?|commands?)",
                rf"how (?:do|can|should|to)(?: (?:i|we|you))? {_BREAK} {_THING}",
                r"i (?:do not|dont|did not|didnt) (?:understand|get|follow)(?: (?:it|this|that"
                r"|anything|you))?|i am (?:lost|confused|stuck)|im (?:lost|confused|stuck)",
                r"where (?:are|were) we|ab kya(?: (?:karna|kare|karu|karein))?(?: hai)?|aage kya"
                r"|samajh nahi aaya|(?:mujhe )?samajh (?:nahi|nahin) aaya",
            ),
        ),
    )
]

_NEGATED = re.compile(
    r"\b(?:dont|do not|didnt mean|never|not(?! working)|no need|without|shouldnt|avoid|mat)\b.*"
    rf"\b(?:{_BREAK}|pause|stop|resume|continue|start|restart|reset|fix|apply|investigate"
    r"|change|do|run|try|touch|save|rescue|repair|make|put|bring|kar|karo|approved?|confirm)\b"
)
# As it was before it broke, or a fresh shop? It could mean both, so it never resets.
_BEFORE = re.compile(
    r"\b(?:make|put|set|bring|take|turn|get|change|go|want|undo)\b.*"
    r"\b(?:previous(?:ly)?|before|earlier|(?:how|the way|as|like|what) it was|used to be)\b"
    r"|^(?:just )?(?:like|as) (?:it was |the )?(?:previous(?: one)?|before|earlier)$"
    r"|\b(?:pehle|pahle) (?:jaisa|jaise|jaisi|wala|wali|ki tarah)\b"
)
# These may be anywhere in a sentence, because they change nothing by themselves: they run tests on
# copies or read a fix back. People ask for the goal ("save the shop"), not for our words.
_INVESTIGATE = re.compile(
    r"\b(?:investigat\w*|diagnos\w*|debug\w*|trouble ?shoot\w*|root cause)\b"
    r"|\bfind(?: out)?\b.*\b(?:cause|reason|problem|issue|bug|wrong|why|happened)\b"
)
_APPLY = re.compile(
    # "How risky is that fix?" is a question about it.
    r"(?<!\bthe )(?<!\bthat )(?<!\bthis )(?<!\byour )(?<!\ba )(?<!\bbest )\bfix(?:es|ing)?\b"
    r"|\b(?:repair\w*|apply|heal|cure|rectify|resolve|solve|restore|roll ?back"
    r"|do the needful|implement|deploy|approve)\b"
    rf"|\b(?:save|rescue|revive|recover) {_THING}\b|^(?:save|rescue|recover)$"
    rf"|\b(?:bring|get) {_THING} (?:back|working|running|up|going)\b|\bbring back {_THING}\b"
    rf"|\bmake {_THING} (?:work|healthy|ok|okay|normal|good|fine|better|run|right)\b"
    r"|\bth[ie]+k (?:se )?kar(?:o|do|na|iye)?\b|\bbacha(?:o|lo| lo| do)\b|\bsudhar(?:o|do| do)\b"
)

# ---------- Approving a fix ----------

Approval = Literal["yes", "no", "unsure"]

# The complete list of sentences that apply a fix. They have the word "yes" or "confirm", or "I
# approve", and next to it only what repeats it or is polite.
# "Haan" is left out on purpose: people also say it for "I am listening", "go on" and "what?",
# and a recogniser writes it for a cough or a hum. It asks again, like every other half yes.
_IT = r"(?:it|this|that|(?:the|this|that) (?:fix|change))"
_YES = re.compile(
    r"(?:yes(?: please)?"
    r"|yes i do"  # not "yes I will", which may go on with "think about it"
    rf"|(?:(?:yes|yeah|yep|ok|okay|sure|haan) )?i (?:do )?(?:approve|confirm)(?: {_IT})?"
    rf"|yes(?: please)? (?:approve|apply)(?: {_IT})?"
    r"|yes(?: please)? do it"
    rf"|(?:yes )?confirm(?: {_IT})?"
    r")(?: (?:now|please|thanks|thank you|sir|madam|maam))*"
)
# An answer that is neither: every word is one of _ANSWER_WORDS, so that "no, stop" stays "stop".
# Then a no is a no, whatever stands next to it.
_NO = re.compile(
    r"\b(?:no|not|nope|nah|never|cannot|nahi+n?|nahee|mat|reject\w*|decline\w*|disapprove\w*"
    r"|refuse\w*|denied|deny|negative|skip|against|unapproved|without)\b"
)
_HALF_YES = re.compile(
    r"\b(?:yes|yeah|yea|yah|yep|yup|ya|ok|okay|sure|right|fine|alright|haan+|han|ha+n?ji|ha|ji"
    r"|th(?:e+|i+)k(?! kar)|go ahead|do it|do that|go for it|apply|please do|i do|proceed|carry on"
    r"|kar (?:do|dijiye|lo)|karo|laga(?:o| do)|approv\w+|a ?prove|confirm\w*|correct"
    r"|absolutely|definitely|certainly|of course|agree\w*|exactly|perfect|great|good|cool|bilkul"
    r"|manzoor|chalega|done|all means|you (?:can|may)|make (?:it so|the change))\b"
)
# No answer at all yet, or one that leaves it open: "why not", "I'm not sure", "pardon?"
_OPEN = re.compile(
    r"\b(?:not (?:\w+ )?(?:sure|certain)|do not (?:know|mind)|no (?:idea|problem|doubt|worries"
    r"|issues?|objections?)|why not|kyu?o?n nahi|not (?:a )?(?:bad|problem)|maybe|perhaps|probably"
    r"|possibly|might|depends|i (?:guess|think|suppose)(?: so)?|shayad|pata nahi|hmm+|h+m|um+|uh+"
    r"|er+m?|eh|huh|pardon|sorry|excuse me|say (?:that|it) again|repeat (?:that|it)|come again"
    r"|once more|one more time|what$|kya$|phir se(?: bolo)?|dobara(?: bolo)?"
    r"|let me (?:think|see))\b"
)
_ANSWER_WORDS = re.compile(
    rf"{_OPEN.pattern}|{_NO.pattern}|{_HALF_YES.pattern}"
    r"|\b(?:i|we|do|did|am|it|this|that|the|a|an|fix|change|to|want|wish|will|would|rather|better|like"
    r"|please|thanks|thank|you|sir|madam|maam|bro|yaar|boss|really|think|so|at|all|now|yet|today"
    r"|just|well|oh|then|way|leave|alone|be|is|hai|h|na|kar|karna|karo|karein|karte|chahiye|mujhe"
    r"|humko|hum|main|ko|isko|ise|yeh|ye|by|have|my|permission|know|mind|go|ahead|done|good|for|of"
    r"|course|nothing|absolutely|definitely|certainly|totally|lets|let|us|sounds?)\b"
)
_DOUBT = re.compile(
    r"i (?:really )?(?:do not (?:know|understand)|am (?:not (?:sure|certain)|unsure))\b"
)
_HESITANT = re.compile(r"\?|\u2026|\.\.|,\s*$|[-\u2013\u2014]\s*$")
_LONG_FORMS = {
    "dont": "do not",
    "didnt": "did not",
    "doesnt": "does not",
    "wont": "will not",
    "wouldnt": "would not",
    "shouldnt": "should not",
    "cant": "cannot",
    "isnt": "is not",
    "im": "i am",
    "ill": "i will",
    "id": "i would",
    "thats": "that is",
    "its": "it is",
}


def approval(text: str) -> Approval | None:
    """Is this an answer to "do you approve?" Only ask while a fix has just been read back.

    "yes" applies it. "no" is a clear no. "unsure" is an answer that is not clear, trails off or
    asks, or words that only show that nothing was understood, so it must be asked again. None is
    something else. Only "yes" applies anything.
    """
    said = " ".join(_LONG_FORMS.get(word, word) for word in _words(text).split())
    if _YES.fullmatch(said):
        return "unsure" if _HESITANT.search(text) else "yes"
    if not said or _DOUBT.match(said):  # nothing said is a noise
        return "unsure"
    if _ANSWER_WORDS.sub("", said).strip():
        return None
    if _NO.search(_OPEN.sub(" ", said)):
        return "no"
    return "unsure" if _HALF_YES.search(said) or _OPEN.search(said) else None


def is_repeat(text: str) -> bool:
    """ "Break it again" means the same problems as last time."""
    return bool(re.search(r"\b(?:again|once more|one more time|another time)\b", _words(text)))


def is_bare_stop(text: str) -> bool:
    """ "Stop" without saying what, so it means whatever is going on. "Stop the shop" says it."""
    said = _words(text)
    named = rf"\b(?:{_PLACE}|clock|time|breaking|every ?thing|all)\b"
    return bool(re.search(r"\bstop\b", said)) and not re.search(named, said)


def suspect_in(text: str) -> str | None:
    """The part of the shop that a sentence names, or None."""
    said = _words(text)
    for name, pattern in _NAMES.items():
        if re.search(rf"\b(?:{pattern})\b", said):
            return name
    return None


def _words(text: str) -> str:
    text = re.sub(r"['\u2019]", "", text.lower())
    return " ".join(re.sub(r"[^\w]+", " ", text).split())


def parse(text: str) -> Command | None:
    said = re.sub(r"\b(what|how|that|it|this|there)s\b", r"\1 is", _words(text))
    if _NEGATED.search(said):
        return "decline"
    rest = said
    while True:
        # Longest first: "start again" is a reset, while "start" with a filler word is not.
        for command, pattern in _COMMANDS:
            if pattern.fullmatch(rest):
                return command
        shorter = _LEAD.sub("", rest, count=1) if _LEAD.match(rest) else _TRAIL.sub("", rest)
        if shorter == rest:
            break
        rest = shorter
    if (is_question(text) or said.startswith("any ")) and _RISK.search(said):
        return "risk"
    if _BEFORE.search(said):
        return "as_before"
    if _INVESTIGATE.search(said):
        return "investigate"
    if _APPLY.search(said) or _APPLY.search(rest):
        return "repair"
    return "forecast" if is_question(text) and _FORECAST.search(said) else None


_RISK = re.compile(
    r"\b(?:risk\w*|danger\w*|downsides?|drawbacks?|disadvantages?|side effects?|trade ?offs?"
    r"|the (?:catch|price|cost)|safe to (?:do|apply|use|approve)"
    rf"|(?:does|will|would|do) (?:it|this|that|{_THE}{_FIX}) cost)\b"
)
_FORECAST = re.compile(
    r"\b(?:will|wont|would|shall|going to|gonna|next|future|ever|forever|again|any ?more|tomorrow"
    r"|soon|lasts|last long(?:er)?|holds?|surviv\w*|handles?|withstand\w*|cope|strong\w*"
    r"|reliable|robust|resilient|permanent\w*|guarantee\w*|promise|safe|secure|protect\w*"
    r"|prevent\w*|immune|if|expect|predict|dobara|kabhi|aage)\b"
)
_QUESTION = re.compile(
    r"^(?:(?:and|so|but|ok|okay|well|hey|now|then) )*(?:who|whos|whats?|which|whose|why|when|where"
    r"|how|hows|is|are|was|were|does|do|did|has|have|had|can|could|will|would|should|may|tell"
    r"|explain|describe|kya|kaun|kaunsa|kyon|kyun|kaise|kitne|kitna|kab|kahan)\b"
)


def is_question(text: str) -> bool:
    return "?" in text or bool(_QUESTION.search(_words(text)))

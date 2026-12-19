-- Pandoc passes math to LaTeX verbatim. Formulas come from the model, from source documents and
-- bibliographic records it read, and from users, so one could otherwise read files (\input,
-- \begin{input}) or run Lua (\directlua) while the PDF is compiled. Only the vocabulary of
-- ordinary mathematics is let through: a formula naming any other control sequence or
-- environment is set as literal code instead. (Raw LaTeX - `{=latex}` spans and blocks - is kept
-- out by the reader's `-raw_attribute`.)

local function set_of(words)
  local set = {}
  for word in words:gmatch("%S+") do
    set[word] = true
  end
  return set
end

local COMMANDS = set_of([[
  alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa varkappa lambda mu
  nu xi omicron pi varpi rho varrho sigma varsigma tau upsilon phi varphi chi psi omega
  Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega
  varGamma varDelta varTheta varLambda varXi varPi varSigma varUpsilon varPhi varPsi varOmega
  aleph beth gimel hbar hslash ell wp Re Im partial nabla infty emptyset varnothing imath jmath
  forall exists nexists neg lnot top bot angle measuredangle triangle square blacksquare Box
  diamond Diamond clubsuit diamondsuit heartsuit spadesuit flat natural sharp prime backprime
  complement surd checkmark dagger ddagger S P copyright pounds
  pm mp times div cdot ast star circ bullet oplus ominus otimes oslash odot bigcirc setminus
  cup cap uplus sqcup sqcap wedge vee land lor amalg wr dotplus ltimes rtimes centerdot
  leq le geq ge neq ne lt gt leqslant geqslant lesssim gtrsim ll gg lll ggg nless ngtr nleq ngeq
  prec succ preceq succeq sim simeq approx approxeq cong equiv doteq triangleq coloneqq eqqcolon
  propto asymp bowtie models vdash dashv vDash Vdash perp parallel nparallel mid nmid smile frown
  in notin ni subset supset subseteq supseteq subsetneq supsetneq nsubseteq nsupseteq sqsubset
  sqsupset sqsubseteq sqsupseteq therefore because
  to gets leftarrow rightarrow Leftarrow Rightarrow leftrightarrow Leftrightarrow longleftarrow
  longrightarrow Longleftarrow Longrightarrow longleftrightarrow Longleftrightarrow mapsto
  longmapsto hookleftarrow hookrightarrow uparrow downarrow updownarrow Uparrow Downarrow
  Updownarrow nearrow searrow swarrow nwarrow leftharpoonup rightharpoonup leftharpoondown
  rightharpoondown rightleftharpoons iff implies impliedby leadsto rightsquigarrow
  xrightarrow xleftarrow xmapsto overrightarrow overleftarrow overleftrightarrow
  sum prod coprod int iint iiint oint bigcup bigcap bigvee bigwedge bigoplus bigotimes bigodot
  biguplus bigsqcup
  lim liminf limsup sup inf max min arg det dim exp ln log lg sin cos tan cot sec csc arcsin
  arccos arctan sinh cosh tanh coth deg gcd lcm hom ker Pr mod bmod pmod pod
  langle rangle lfloor rfloor lceil rceil lvert rvert lVert rVert vert Vert backslash
  left right middle big Big bigg Bigg bigl bigr bigm Bigl Bigr Bigm biggl biggr biggm Biggl Biggr
  Biggm
  frac dfrac tfrac cfrac sqrt binom dbinom tbinom choose over
  hat widehat tilde widetilde bar overline underline vec dot ddot dddot check breve acute grave
  mathring overbrace underbrace overset underset stackrel boxed cancel
  mathrm mathbf mathit mathsf mathtt mathcal mathbb mathfrak mathscr mathnormal boldsymbol bm
  text textrm textbf textit textsf texttt textnormal textup emph mbox operatorname mathop
  mathbin mathrel mathord mathpunct mathopen mathclose mathinner
  displaystyle textstyle scriptstyle scriptscriptstyle limits nolimits substack
  quad qquad enspace thinspace medspace thickspace negthinspace hspace phantom hphantom
  vphantom mathstrut strut
  ldots cdots vdots ddots dots dotsc dotsb dotsm dotsi dotso colon
  tag notag nonumber color textcolor
  not hline cline lbrace rbrace smash intercal textsc pmb genfrac mathclap mathllap mathrlap
  coloneq xleftrightarrow leqq geqq nrightarrow nleftarrow nLeftarrow nRightarrow
  twoheadrightarrow twoheadleftarrow lhd rhd unlhd unrhd ncong bigstar lessgtr gtrless
  subsetneqq supsetneqq varpropto Subset Supset Cap Cup eth mho Bbbk circledast circledcirc
  boxplus boxminus boxtimes lozenge blacklozenge blacktriangle vartriangle
  begin end
]])

local ENVIRONMENTS = set_of([[
  matrix pmatrix bmatrix Bmatrix vmatrix Vmatrix smallmatrix cases dcases rcases aligned
  alignedat gathered split array subarray align alignat gather equation multline eqnarray
]])

local function unsafe(tex)
  -- ^^5c is a backslash to TeX.
  if tex:find("^^", 1, true) then
    return true
  end
  -- `\\` is a line break, not the start of a control sequence (`a \\b` is not `\b`).
  tex = tex:gsub("\\\\", " ")
  local environments = 0
  for name in tex:gmatch("\\(%a+)") do
    if not COMMANDS[name] then
      return true
    end
    if name == "begin" or name == "end" then
      environments = environments + 1
    end
  end
  -- \begin{X} runs the command X: every \begin and \end must name a math environment in braces.
  local named = 0
  for name, environment in tex:gmatch("\\(%a+)%s*{%s*(%a+)%*?%s*}") do
    if name == "begin" or name == "end" then
      if not ENVIRONMENTS[environment] then
        return true
      end
      named = named + 1
    end
  end
  return named ~= environments
end

function Math(el)
  if unsafe(el.text) then
    local delimiter = el.mathtype == "DisplayMath" and "$$" or "$"
    return pandoc.Code(delimiter .. el.text .. delimiter)
  end
end

-- `::: tex-toc` (engine.assemble.latex.TOC_CLASS): the table of contents, the one LaTeX command
-- the engine itself places in a document.
function Div(el)
  if el.classes:includes("tex-toc") then
    return pandoc.RawBlock("latex", "\\tableofcontents")
  end
end

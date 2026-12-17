/- Unified streaming JSONL corpus exporter for Lean 4.
   Counts const and Sort reference multiplicities in linear time over shared Expr DAGs
   (following ABFM 2603.20396 §3.1), filters non-safe (`unsafe`/`partial`, including
   compiler `_unsafe_rec` stubs) by default so safe Lean graphs remain strictly acyclic,
   flags `opaque`/`partial_def` shells and compiler-internal declarations, and computes
   strict alpha-normalized DAG stats plus optional multi-form source token splits. -/
import Lean

open Lean
set_option maxRecDepth 1000000
set_option maxHeartbeats 0

-- BEGIN MAAM_SHARED_SYNTAX
namespace MAAMSyntax

abbrev RefCounts := Std.HashMap Name Nat

def sortName : Name := Name.mkSimple "@Sort"

def bumpCount (counts : RefCounts) (name : Name) : RefCounts :=
  counts.insert name (counts.getD name 0 + 1)

def kindOf (info : ConstantInfo) : String :=
  match info with
  | .thmInfo _ => "theorem"
  | .axiomInfo _ => "axiom"
  | .defnInfo _ => "definition"
  | .inductInfo _ => "inductive"
  | .ctorInfo _ => "constructor"
  | .recInfo _ => "recursor"
  | .opaqueInfo _ => "opaque"
  | .quotInfo _ => "quotient"

def isNonSafe (info : ConstantInfo) : Bool :=
  info.isUnsafe || info.isPartial

def isCompilerUnsafeRec (name : Name) : Bool :=
  (Lean.Compiler.isUnsafeRecName? name).isSome

def isPartialDefStub (env : Environment) (name : Name) (info : ConstantInfo) : Bool :=
  match info with
  | .opaqueInfo _ => (env.find? (name ++ `_unsafe_rec)).isSome
  | _ => false

def isCompilerInternal (name : Name) : Bool :=
  (privateToUserName name).isInternalDetail

def displayDeclName (name : Name) : String :=
  if isPrivateName name then
    (privateToUserName name).toString
  else
    name.toString

def isSorryName (name : Name) : Bool :=
  let s := name.toString
  s == "sorryAx" || s == "Lean.sorryAx"

def stripMData (e : Expr) : Expr :=
  match e with
  | .mdata _ inner => stripMData inner
  | other => other

def exprChildren : Expr → Array Expr
  | .app f x => #[f, x]
  | .lam _ t b _ | .forallE _ t b _ => #[t, b]
  | .letE _ t v b _ => #[t, v, b]
  | .mdata _ x | .proj _ _ x => #[x]
  | _ => #[]

/-- Exact arbitrary-precision `log2` as `Float` using top 48 bits; never overflows. -/
def natLog2Float (n : Nat) : Float :=
  if n == 0 then 0.0
  else
    let b := n.log2
    let shift := if b > 48 then b - 48 else 0
    let top := n >>> shift
    Float.ofNat shift + (Float.log (Float.ofNat top) / Float.log 2.0)

/-- Linear-time bottom-up strict alpha-normalization:
    strips all `.mdata` wrappers and normalizes binder names to `Name.anonymous`
    so `ExprStructEq` deduplication is strictly invariant under alpha-renaming
    and metadata wrappers. -/
def alphaNorm (root : Expr) : Expr := Id.run do
  let mut seen : Std.HashSet ExprStructEq := {}
  let mut pending : Array (Expr × Bool) := #[(root, false)]
  let mut order : Array Expr := #[]
  while !pending.isEmpty do
    let (e, finish) := pending.back!
    pending := pending.pop
    if finish then
      order := order.push e
    else if !(seen.contains ⟨e⟩) then
      seen := seen.insert ⟨e⟩
      pending := pending.push (e, true)
      for child in exprChildren e do
        pending := pending.push (child, false)
  let mut memo : Std.HashMap ExprStructEq Expr := {}
  for e in order do
    let norm := match e with
      | .mdata _ x => memo.getD ⟨x⟩ x
      | .app f x => .app (memo.getD ⟨f⟩ f) (memo.getD ⟨x⟩ x)
      | .lam _ t b bi => .lam .anonymous (memo.getD ⟨t⟩ t) (memo.getD ⟨b⟩ b) bi
      | .forallE _ t b bi => .forallE .anonymous (memo.getD ⟨t⟩ t) (memo.getD ⟨b⟩ b) bi
      | .letE _ t v b nd =>
        .letE .anonymous (memo.getD ⟨t⟩ t) (memo.getD ⟨v⟩ v) (memo.getD ⟨b⟩ b) nd
      | .proj s i x => .proj s i (memo.getD ⟨x⟩ x)
      | other => other
    memo := memo.insert ⟨e⟩ norm
  return memo.getD ⟨root⟩ root

structure AlphaDagStats where
  uniqueNodes : Nat
  compoundUniqueNodes : Nat
  treeToDagLog2 : Float
  compoundTreeToDagLog2 : Float
  directConsts : List Name

/-- Linear-time strict alpha-normalized Expr DAG statistics.
    Computes:
    - `uniqueNodes`: exact unique node count in the alpha-normalized, mdata-free DAG
    - `compoundUniqueNodes`: unique non-leaf compound nodes (app/lam/forallE/letE/proj)
    - `treeToDagLog2`: `log2(treeNodes / uniqueNodes)` (exact bottom-up DP, overflow-safe)
    - `compoundTreeToDagLog2`: `log2(compoundTreeNodes / compoundUniqueNodes)` for factorable redundancy
    - `directConsts`: deduplicated referenced constant names -/
def alphaExprDagStats (root : Expr) : AlphaDagStats := Id.run do
  let norm := alphaNorm root
  let mut seen : Std.HashSet ExprStructEq := {}
  let mut pending : Array (Expr × Bool) := #[(norm, false)]
  let mut order : Array Expr := #[]
  while !pending.isEmpty do
    let (e, finish) := pending.back!
    pending := pending.pop
    if finish then
      order := order.push e
    else if !(seen.contains ⟨e⟩) then
      seen := seen.insert ⟨e⟩
      pending := pending.push (e, true)
      for child in exprChildren e do
        pending := pending.push (child, false)
  let mut uniqueNodes : Nat := 0
  let mut compoundUniqueNodes : Nat := 0
  let mut consts : Std.HashSet Name := {}
  let mut treeMemo : Std.HashMap ExprStructEq Nat := {}
  let mut compTreeMemo : Std.HashMap ExprStructEq Nat := {}
  for e in order do
    uniqueNodes := uniqueNodes + 1
    let mut tSize : Nat := 1
    let mut cSize : Nat := 0
    match e with
    | .const n _ =>
      consts := consts.insert n
    | .app f x =>
      compoundUniqueNodes := compoundUniqueNodes + 1
      tSize := 1 + treeMemo.getD ⟨f⟩ 1 + treeMemo.getD ⟨x⟩ 1
      cSize := 1 + compTreeMemo.getD ⟨f⟩ 0 + compTreeMemo.getD ⟨x⟩ 0
    | .lam _ t b _ | .forallE _ t b _ =>
      compoundUniqueNodes := compoundUniqueNodes + 1
      tSize := 1 + treeMemo.getD ⟨t⟩ 1 + treeMemo.getD ⟨b⟩ 1
      cSize := 1 + compTreeMemo.getD ⟨t⟩ 0 + compTreeMemo.getD ⟨b⟩ 0
    | .letE _ t v b _ =>
      compoundUniqueNodes := compoundUniqueNodes + 1
      tSize := 1 + treeMemo.getD ⟨t⟩ 1 + treeMemo.getD ⟨v⟩ 1 + treeMemo.getD ⟨b⟩ 1
      cSize := 1 + compTreeMemo.getD ⟨t⟩ 0 + compTreeMemo.getD ⟨v⟩ 0 + compTreeMemo.getD ⟨b⟩ 0
    | .proj _ _ x =>
      compoundUniqueNodes := compoundUniqueNodes + 1
      tSize := 1 + treeMemo.getD ⟨x⟩ 1
      cSize := 1 + compTreeMemo.getD ⟨x⟩ 0
    | _ => pure ()
    treeMemo := treeMemo.insert ⟨e⟩ tSize
    compTreeMemo := compTreeMemo.insert ⟨e⟩ cSize
  let totalTree := treeMemo.getD ⟨norm⟩ 1
  let totalCompTree := compTreeMemo.getD ⟨norm⟩ 0
  let tRatio :=
    if uniqueNodes == 0 || totalTree <= uniqueNodes then 0.0
    else natLog2Float totalTree - natLog2Float uniqueNodes
  let cRatio :=
    if compoundUniqueNodes == 0 || totalCompTree <= compoundUniqueNodes then 0.0
    else natLog2Float totalCompTree - natLog2Float compoundUniqueNodes
  return {
    uniqueNodes,
    compoundUniqueNodes,
    treeToDagLog2 := tRatio,
    compoundTreeToDagLog2 := cRatio,
    directConsts := consts.toList,
  }

/-- Lightweight linear-time shared-Expr constant collector for transitive axiom closure walks.
    Avoids allocating alpha-normalized Expr trees or bigint tree-size DP over thousands of
    external Init/Mathlib dependencies whose DAG sizes are not being measured. -/
def collectDirectConsts (root : Expr) : List Name := Id.run do
  let mut seen : Std.HashSet ExprStructEq := {}
  let mut pending : Array Expr := #[root]
  let mut consts : Std.HashSet Name := {}
  while !pending.isEmpty do
    let e := pending.back!
    pending := pending.pop
    if seen.contains ⟨e⟩ then continue
    seen := seen.insert ⟨e⟩
    match e with
    | .const n _ => consts := consts.insert n
    | _ =>
      for child in exprChildren e do
        if !(seen.contains ⟨child⟩) then
          pending := pending.push child
  return consts.toList

partial def collectTree (e : Expr) (acc : RefCounts := {}) : RefCounts :=
  match e with
  | .const n _ => bumpCount acc n
  | .sort _ => bumpCount acc sortName
  | .app f x => collectTree x (collectTree f acc)
  | .lam _ t b _ | .forallE _ t b _ => collectTree b (collectTree t acc)
  | .letE _ t v b _ => collectTree b (collectTree v (collectTree t acc))
  | .mdata _ x | .proj _ _ x => collectTree x acc
  | _ => acc

def collectShared (root : Expr) : RefCounts := Id.run do
  let mut seen : Std.HashSet ExprStructEq := {}
  let mut pending : Array (Expr × Bool) := #[(root, false)]
  let mut order : Array Expr := #[]
  while !pending.isEmpty do
    let (e, finish) := pending.back!
    pending := pending.pop
    if finish then
      order := order.push e
    else if !(seen.contains ⟨e⟩) then
      seen := seen.insert ⟨e⟩
      pending := pending.push (e, true)
      for child in exprChildren e do pending := pending.push (child, false)
  let mut multiplicity : Std.HashMap ExprStructEq Nat := ({} : Std.HashMap ExprStructEq Nat).insert ⟨root⟩ 1
  let mut result : RefCounts := {}
  for e in order.reverse do
    let count := multiplicity.getD ⟨e⟩ 0
    match e with
    | .const name _ => result := result.insert name (result.getD name 0 + count)
    | .sort _ => result := result.insert sortName (result.getD sortName 0 + count)
    | _ =>
      for child in exprChildren e do
        let key : ExprStructEq := ⟨child⟩
        multiplicity := multiplicity.insert key (multiplicity.getD key 0 + count)
  return result

def collectRefCounts (root : Expr) : RefCounts := Id.run do
  let mut pending := #[root]
  let mut result : RefCounts := {}
  let mut steps := 0
  while !pending.isEmpty && steps < 4096 do
    let e := pending.back!
    pending := pending.pop
    steps := steps + 1
    match e with
    | .const name _ => result := bumpCount result name
    | .sort _ => result := bumpCount result sortName
    | _ =>
      for child in exprChildren e do pending := pending.push child
  return if pending.isEmpty then result else collectShared root

-- Unified contextual Lean 4 syntax parser & multi-form signature/body splitter.

structure ParseFailure where
  startByte : Nat
  endByte : Nat
  message : String
  deriving Inhabited

structure ParsedSource where
  map : FileMap
  commands : Array Syntax
  headerStarts : Array Nat
  commandStarts : Array Nat
  starts : Array Nat
  coreStarts : Array Nat
  failures : Array ParseFailure := #[]
  contextError : Option String := none
  deriving Inhabited

partial def leaves (stx : Syntax) (omitModifiers := false) : Array Nat :=
  match stx with
  | .missing => #[]
  | .atom (.original _ pos _ _) _ => #[pos.byteIdx]
  | .ident (.original _ pos _ _) _ _ _ => #[pos.byteIdx]
  | .node _ kind args =>
    let ks := kind.toString
    if ks.endsWith ".docComment" || ks.endsWith ".moduleDoc"
        || (omitModifiers && ks.endsWith ".declModifiers") then #[]
    else args.foldl (fun acc s => acc ++ leaves s omitModifiers) #[]
  | _ => #[]

def uniqueStarts (starts : Array Nat) : Array Nat := Id.run do
  let mut result : Array Nat := #[]
  for pos in starts.qsort (· < ·) do
    if result.back? != some pos then result := result.push pos
  return result

def lowerBound (a : Array Nat) (value : Nat) : Nat := Id.run do
  let mut low := 0
  let mut high := a.size
  while low < high do
    let mid := (low + high) / 2
    if a[mid]! < value then low := mid + 1 else high := mid
  return low

/-- Count unique sorted token starts falling in the union of `[startByte, endByte)` spans.
    Prevents overlapping declaration spans (e.g. `@[to_additive]`) from double-counting tokens. -/
def countCoveredTokens (tokenStarts : Array Nat) (spans : Array (Nat × Nat)) : Nat := Id.run do
  if tokenStarts.isEmpty || spans.isEmpty then return 0
  let sorted := spans.qsort (fun a b => a.1 < b.1 || (a.1 == b.1 && a.2 < b.2))
  let mut merged : Array (Nat × Nat) := #[]
  for (s, e) in sorted do
    if s >= e then continue
    match merged.back? with
    | some (ms, me) =>
      if s <= me then
        merged := merged.pop.push (ms, max me e)
      else
        merged := merged.push (s, e)
    | none => merged := merged.push (s, e)
  let mut covered := 0
  let mut idx := 0
  for pos in tokenStarts do
    while idx < merged.size && merged[idx]!.2 <= pos do
      idx := idx + 1
    if idx < merged.size && merged[idx]!.1 <= pos && pos < merged[idx]!.2 then
      covered := covered + 1
  return covered

def sliceBytes (s : String) (startByte endByte : Nat) : String :=
  if startByte >= endByte then ""
  else String.fromUTF8! (s.toUTF8.extract startByte endByte)

def trimLeftSpaces (s : String) : String :=
  let bytes := s.toUTF8
  let rec go (i : Nat) : String :=
    if h : i < bytes.size then
      let b := bytes[i]
      if b == 32 || b == 9 || b == 10 || b == 13 then go (i + 1)
      else String.fromUTF8! (bytes.extract i bytes.size)
    else ""
  termination_by bytes.size - i
  go 0

def hasLocalModifier (cmd : Syntax) : Bool :=
  if h : 2 < cmd.getArgs.size then
    let attrKind := cmd.getArgs[2]
    attrKind.getKind == `Lean.Parser.Term.attrKind &&
      attrKind.getArgs.any fun arg =>
        arg.getKind == `Lean.Parser.Term.local ||
        arg.getArgs.any (·.getKind == `Lean.Parser.Term.local)
  else
    false

/-- Replay parser context without re-elaborating proofs.
    When `strict := true` (controlled audits), parse errors throw immediately.
    When `strict := false` (full-corpus exports), failed commands are isolated. -/
def parseSource (env : Environment) (fileName source : String) (strict := false) : IO ParsedSource := do
  let inputCtx := Parser.mkInputContext source fileName
  let (header, initial, headerMessages) ← Parser.parseHeader inputCtx
  if strict && headerMessages.hasErrors then
    throw <| IO.userError s!"source header failed: {fileName}"
  let headerStarts := uniqueStarts (leaves header)
  let action : Lean.Elab.Frontend.FrontendM ParsedSource := do
    let mut commands : Array Syntax := #[]
    let mut cmdStarts : Array Nat := #[]
    let mut coreStarts : Array Nat := #[]
    let mut failures : Array ParseFailure := #[]
    let mut contextError := if headerMessages.hasErrors then some "module header parse failed" else none
    repeat
      Lean.Elab.Frontend.updateCmdPos
      let state ← Lean.Elab.Frontend.getCommandState
      let oldState ← Lean.Elab.Frontend.getParserState
      let scope := state.scopes.head!
      let (cmd, next, messages) := Parser.parseCommand inputCtx
        { env := state.env, options := scope.opts, currNamespace := scope.currNamespace, openDecls := scope.openDecls }
        oldState {}
      Lean.Elab.Frontend.setParserState next
      Lean.Elab.Frontend.setMessages {}
      let kind := cmd.getKind.toString
      let text := trimLeftSpaces (sliceBytes source (cmd.getPos?.getD oldState.pos).byteIdx (cmd.getTailPos?.getD next.pos).byteIdx)
      let thisStarts := uniqueStarts (leaves cmd)
      let commandStart := thisStarts[0]?.getD oldState.pos.byteIdx
      let commandFailed := next.recovering || messages.toList.any (fun msg =>
        msg.severity == .error && (inputCtx.fileMap.ofPosition msg.pos).byteIdx >= commandStart)
      if strict && (messages.hasErrors || next.recovering) then
        throw <| IO.userError s!"source command failed to parse: {fileName}"
      if messages.hasErrors then
        failures := failures.push
          { startByte := oldState.pos.byteIdx
            endByte := if commandFailed then next.pos.byteIdx else commandStart
            message := s!"command parse failed at line {(inputCtx.fileMap.toPosition oldState.pos).line}; kind={kind}" }
        if ["local ", "open ", "namespace ", "section", "noncomputable section", "end"].any (fun p => text.startsWith p) then
          contextError := some "a parser-context command failed to parse"
      if !commandFailed then
        commands := commands.push cmd
        cmdStarts := cmdStarts ++ thisStarts
        coreStarts := coreStarts ++ leaves cmd true
        let localSyntax := (kind.endsWith ".notation" || kind.endsWith ".mixfix" || kind.endsWith ".syntax") && hasLocalModifier cmd
        if ["Lean.Parser.Command.namespace", "Lean.Parser.Command.section",
            "Lean.Parser.Command.noncomputableSection", "Lean.Parser.Command.end",
            "Lean.Parser.Command.open", "Lean.Parser.Command.set_option"].contains kind || localSyntax then
          Lean.Elab.Frontend.elabCommandAtFrontend cmd
          if (← Lean.Elab.Frontend.getCommandState).messages.hasErrors then
            if strict then
              throw <| IO.userError s!"source context replay failed: {kind}"
            contextError := some s!"parser context replay failed: {kind}"
          Lean.Elab.Frontend.setMessages {}
      if Parser.isTerminalCommand cmd then break
      if next.pos <= oldState.pos then
        if strict then
          throw <| IO.userError "source parser made no progress"
        contextError := some "command parser made no progress"
        break
    let uniqCmd := uniqueStarts cmdStarts
    let uniqAll := uniqueStarts (headerStarts ++ uniqCmd)
    return {
      map := inputCtx.fileMap,
      commands,
      headerStarts,
      commandStarts := uniqCmd,
      starts := uniqAll,
      coreStarts := uniqueStarts coreStarts,
      failures,
      contextError,
    }
  let (result, _) ← (action.run { inputCtx }).run
    { commandState := Lean.Elab.Command.mkState env {} {}, parserState := initial, cmdPos := 0 }
  return result

partial def findDeclarationAt (selected : Nat) (stx : Syntax) : Option Syntax :=
  if stx.getKind.toString == "Lean.Parser.Command.declaration" then
    let pos := uniqueStarts (leaves stx)
    if !pos.isEmpty && pos[0]! <= selected && selected <= pos.back! then some stx else none
  else
    stx.getArgs.findSome? (findDeclarationAt selected)

/-- Locate the top-level value body node of a declaration (avoiding descending into nested `where` auxiliaries). -/
partial def findDeclValueNode (stx : Syntax) : Option (String × Syntax) :=
  let k := stx.getKind.toString
  if k == "Lean.Parser.Command.declValSimple" then some ("declValSimple", stx)
  else if k == "Lean.Parser.Command.declValEqns" then some ("declValEqns", stx)
  else if k == "Lean.Parser.Command.whereStructInst" then some ("whereStructInst", stx)
  else if k == "Lean.Parser.Term.whereDecls" || k == "Lean.Parser.Command.mutual" then none
  else stx.getArgs.findSome? findDeclValueNode

structure DeclSplitResult where
  status : String
  splitStatus : String
  declarationTokens : Option Nat := none
  tokensWithoutModifiers : Option Nat := none
  signatureTokens : Option Nat := none
  bodyTokens : Option Nat := none
  separatorTokens : Option Nat := none
  selectedName : Option String := none
  startLine : Option Nat := none
  endLine : Option Nat := none
  startByte : Option Nat := none
  endByte : Option Nat := none
  error : Option String := none

/-- Split a single declaration's syntax tokens into `(signatureTokens, bodyTokens)` when it uses
    `declValSimple` (`:=`), `declValEqns` (`|`), or `whereStructInst` (`where`).
    Never estimates or guesses for unsupported/generated forms (`splitStatus = "unsplit"`). -/
def splitDeclSyntax (targetStx : Syntax) : Option (String × Nat × Nat × Nat × Nat) := do
  let targetPositions := uniqueStarts (leaves targetStx)
  if targetPositions.isEmpty then none
  let (valKind, valNode) ← findDeclValueNode targetStx
  if valKind == "declValSimple" || valKind == "whereStructInst" then
    let delimiter ← valNode[0].getPos?
    let sig := targetPositions.filter (· < delimiter.byteIdx)
    let body := targetPositions.filter (· > delimiter.byteIdx)
    if sig.isEmpty || sig.size + body.size + 1 != targetPositions.size then none
    let tag := if valKind == "declValSimple" then "parsed_simple_declaration" else "parsed_where_struct_declaration"
    some (tag, sig.size, body.size, 1, targetPositions.size)
  else
    -- `declValEqns`: starts directly at the first `|` branch (separator_tokens = 0).
    let valPositions := uniqueStarts (leaves valNode)
    let firstValPos ← valPositions[0]?
    let sig := targetPositions.filter (· < firstValPos)
    let body := targetPositions.filter (· >= firstValPos)
    if sig.isEmpty || sig.size + body.size != targetPositions.size then none
    some ("parsed_eqns_declaration", sig.size, body.size, 0, targetPositions.size)

def inspectDeclSource (env : Environment) (name : Name) (source : ParsedSource) : DeclSplitResult := Id.run do
  let range := declRangeExt.find? (level := .exported) env name <|>
    declRangeExt.find? (level := .server) env name
  let some range := range
    | return { status := "no_declaration_range", splitStatus := "no_declaration_range" }
  if let some err := source.contextError then
    return { status := "source_context_error", splitStatus := "source_context_error", error := some err }
  let startPos := source.map.ofPosition range.range.pos
  let stopPos := source.map.ofPosition range.range.endPos
  for failure in source.failures do
    if failure.startByte < stopPos.byteIdx && startPos.byteIdx < failure.endByte then
      return { status := "source_parse_error", splitStatus := "source_parse_error", error := some failure.message }
  let selectedStart := source.map.ofPosition range.selectionRange.pos
  let selectedEnd := source.map.ofPosition range.selectionRange.endPos
  let selected := sliceBytes source.map.source selectedStart.byteIdx selectedEnd.byteIdx
  let userName := (privateToUserName name.eraseMacroScopes).toString
  let named := selected == userName || userName.endsWith ("." ++ selected)
  let declCount := lowerBound source.starts stopPos.byteIdx - lowerBound source.starts startPos.byteIdx
  let coreCount := lowerBound source.coreStarts stopPos.byteIdx - lowerBound source.coreStarts startPos.byteIdx
  let baseStatus := if named && !selected.isEmpty then "named_source" else "shared_or_generated_source"
  let mut splitStatus := "unsplit"
  let mut sigTok : Option Nat := none
  let mut bodyTok : Option Nat := none
  let mut sepTok : Option Nat := none
  let mut exactDeclTok : Nat := declCount
  if named && !selected.isEmpty then
    let selByte := selectedStart.byteIdx
    for cmd in source.commands do
      let positions := uniqueStarts (leaves cmd)
      if positions.isEmpty then continue
      if positions[0]! <= selByte && selByte <= positions.back! then
        let targetOpt :=
          match findDeclarationAt selByte cmd with
          | some d => some d
          | none =>
            if cmd.getKind.toString == "Lean.Parser.Command.mutual" then none else some cmd
        if let some targetStx := targetOpt then
          if let some (tag, sCnt, bCnt, sepCnt, totCnt) := splitDeclSyntax targetStx then
            splitStatus := tag
            sigTok := some sCnt
            bodyTok := some bCnt
            sepTok := some sepCnt
            exactDeclTok := totCnt
        break
  return {
    status := baseStatus,
    splitStatus,
    declarationTokens := some exactDeclTok,
    tokensWithoutModifiers := some coreCount,
    signatureTokens := sigTok,
    bodyTokens := bodyTok,
    separatorTokens := sepTok,
    selectedName := some selected,
    startLine := some range.range.pos.line,
    endLine := some range.range.endPos.line,
    startByte := some startPos.byteIdx,
    endByte := some stopPos.byteIdx,
  }

def declSplitToSourceJson (r : DeclSplitResult) : Json := Id.run do
  let mut fields : List (String × Json) := [
    ("status", toJson r.status),
    ("split_status", toJson r.splitStatus)
  ]
  if let some err := r.error then
    fields := fields ++ [("error", toJson err)]
  if let some t := r.declarationTokens then
    fields := fields ++ [("tokens", toJson t)]
  if let some c := r.tokensWithoutModifiers then
    fields := fields ++ [("tokens_without_modifiers", toJson c)]
  if let some s := r.signatureTokens then
    fields := fields ++ [("signature_tokens", toJson s)]
  if let some b := r.bodyTokens then
    fields := fields ++ [("body_tokens", toJson b)]
  if let some sep := r.separatorTokens then
    fields := fields ++ [("separator_tokens", toJson sep)]
  if let some sel := r.selectedName then
    fields := fields ++ [("selected_name", toJson sel)]
  if let some sl := r.startLine then
    fields := fields ++ [("start_line", toJson sl)]
  if let some el := r.endLine then
    fields := fields ++ [("end_line", toJson el)]
  if let some sb := r.startByte then
    fields := fields ++ [("start_byte", toJson sb)]
  if let some eb := r.endByte then
    fields := fields ++ [("end_byte", toJson eb)]
  Json.mkObj fields

/-- Self-check shared counting, strict alpha-DAG invariance, and multi-form syntax splitting. -/
def runSelfChecks (env : Environment) : IO Unit := do
  -- 1. Reference counts & 2^80 DAG stress test.
  let leaf := Expr.const `MAAMCountingTest.leaf []
  let sortExpr := Expr.sort .zero
  let sample := Expr.letE `x sortExpr (Expr.app leaf (Expr.mdata {} leaf))
    (Expr.lam `y sortExpr (Expr.forallE `z sortExpr (Expr.proj `Ignored 0 leaf) .default) .default) false
  let same (a b : RefCounts) := a.size == b.size && a.toList.all (fun (n, k) => b.getD n 0 == k)
  if !(same (collectTree sample) (collectShared sample)) || !(same (collectTree sample) (collectRefCounts sample)) then
    throw <| IO.userError "shared-expression reference counts disagree with tree walk"
  let counts := collectRefCounts sample
  if counts.getD `MAAMCountingTest.leaf 0 != 3 || counts.getD sortName 0 != 3 || counts.size != 2 then
    throw <| IO.userError "expression constructor occurrence check failed"
  let mut shared := leaf
  for _ in [:80] do shared := Expr.app shared shared
  let bigCounts := collectRefCounts shared
  if bigCounts.size != 1 || bigCounts.getD `MAAMCountingTest.leaf 0 != (2 : Nat)^80 then
    throw <| IO.userError "shared-expression 2^80 stress check failed"

  -- 2. Strict alpha-equivalence & mdata invariance on DAG node counting.
  let lamShort := Expr.lam `x sortExpr (Expr.bvar 0) .default
  let lamLong := Expr.mdata {} (Expr.lam `veryLongDescriptiveVariableName sortExpr (Expr.mdata {} (Expr.bvar 0)) .default)
  let pairSame := Expr.app lamShort lamLong
  let s1 := alphaExprDagStats lamShort
  let s2 := alphaExprDagStats lamLong
  let sPair := alphaExprDagStats pairSame
  if s1.uniqueNodes != s2.uniqueNodes || s1.uniqueNodes != 3 then
    throw <| IO.userError s!"alpha-DAG invariance failed: short={s1.uniqueNodes}, long={s2.uniqueNodes}"
  -- In `app lamShort lamLong`, after alpha-norm both children are identical, so uniqueNodes = 1 (app) + 3 = 4!
  if sPair.uniqueNodes != 4 then
    throw <| IO.userError s!"alpha-DAG deduplication across renamed binders failed: got {sPair.uniqueNodes}, expected 4"
  let bigDag := alphaExprDagStats shared
  if bigDag.uniqueNodes != 81 || bigDag.compoundUniqueNodes != 80 || bigDag.treeToDagLog2 < 70.0 then
    throw <| IO.userError s!"alpha-DAG 2^80 treeToDagLog2 check failed: nodes={bigDag.uniqueNodes}, log2={bigDag.treeToDagLog2}"

  -- 3. Multi-form syntax token & split checks.
  let examples : List (String × Nat) := [
    ("theorem isOpenMap_proj : IsOpenMap Z.proj := Z.toFiberBundleCore.isOpenMap_proj", 7),
    ("theorem integrable : Integrable f μ := f.continuous.integrable_of_hasCompactSupport f.hasCompactSupport", 9),
    ("theorem infinitesimal_zero : Infinitesimal 0 := isSt_refl_real 0", 8),
    ("/- outer /- nested -/ -/ /-- docs -/ theorem tiny : P := Q -- trailing", 6),
    ("def text : String := \"a b /- c -/\"", 6)]
  for (text, expected) in examples do
    let parsed ← IO.ofExcept <| Parser.runParserCategory env `command text
    let count := (uniqueStarts (leaves parsed)).size
    if count != expected then
      throw <| IO.userError s!"Lean parser token check failed: expected {expected}, got {count}: {text}"

  -- Check declValSimple, declValEqns, and whereStructInst splitting.
  let stxSimple ← IO.ofExcept <| Parser.runParserCategory env `command "theorem t (a : Nat) : a = a := rfl"
  match splitDeclSyntax stxSimple with
  | some ("parsed_simple_declaration", sigN, bodyN, 1, totN) =>
    if sigN + bodyN + 1 != totN || bodyN != 1 then
      throw <| IO.userError s!"unexpected declValSimple split: sig={sigN} body={bodyN} tot={totN}"
  | _ => throw <| IO.userError "failed to split declValSimple"

  let stxEqns ← IO.ofExcept <| Parser.runParserCategory env `command "def f : Nat → Nat\n  | 0 => 0\n  | n + 1 => n"
  match splitDeclSyntax stxEqns with
  | some ("parsed_eqns_declaration", sigN, bodyN, 0, totN) =>
    if sigN + bodyN != totN || sigN == 0 || bodyN == 0 then
      throw <| IO.userError s!"unexpected declValEqns split: sig={sigN} body={bodyN} tot={totN}"
  | _ => throw <| IO.userError "failed to split declValEqns"

  let stxWhere ← IO.ofExcept <| Parser.runParserCategory env `command "def p : Prod Nat Nat where\n  fst := 1\n  snd := 2"
  match splitDeclSyntax stxWhere with
  | some ("parsed_where_struct_declaration", sigN, bodyN, 1, totN) =>
    if sigN + bodyN + 1 != totN || sigN == 0 || bodyN == 0 then
      throw <| IO.userError s!"unexpected whereStructInst split: sig={sigN} body={bodyN} tot={totN}"
  | _ => throw <| IO.userError "failed to split whereStructInst"

  -- Check variable block is included in module commandStarts while import header is excluded.
  let modSrc := "import Init\nvariable (x : Nat)\ntheorem vtest : x = x := rfl\n"
  let parsedMod ← parseSource env "mod-check" modSrc (strict := true)
  if parsedMod.headerStarts.size == 0 || parsedMod.commandStarts.size >= parsedMod.starts.size then
    throw <| IO.userError "header vs command token separation failed"
  let declOnly := match parsedMod.commands[1]? with | some c => (uniqueStarts (leaves c)).size | none => 0
  if parsedMod.commandStarts.size <= declOnly then
    throw <| IO.userError "module commandStarts failed to account for variable block tokens"
  -- Overlapping spans (e.g. `@[to_additive]`) must not double-count covered tokens.
  if countCoveredTokens #[0, 5, 10, 20, 30] #[(0, 12), (0, 12), (10, 25)] != 4 then
    throw <| IO.userError "countCoveredTokens interval-union deduplication check failed"

  let fixture := "namespace MAAMSourceCheck\n@[inherit_doc] local infix:50 \" ≺ \" => LT.lt\ntheorem localTest (a b : Nat) (h : a ≺ b) : a < b := h\ndef field (x : Nat × Nat) := x.1.eq_self\ndef text := s!\"\\{ {repr (1, 2).1} }\"\nend MAAMSourceCheck"
  let source ← parseSource env "parser-check" fixture
  if source.contextError.isSome || !source.failures.isEmpty || source.starts.isEmpty then
    throw <| IO.userError "contextual parser check failed on local notation, numeric field access, or string interpolation"
  let recovery ← parseSource env "recovery-check" "theorem beforeError : True := True.intro\n#maam_invalid_syntax\ntheorem afterError : True := True.intro"
  if recovery.contextError.isSome || recovery.failures.isEmpty || !(recovery.starts.any (· > 70)) then
    throw <| IO.userError "source parser failed to isolate an invalid command from later declarations"
  let protectedSyntax ← IO.ofExcept <| Parser.runParserCategory env `command "protected theorem integrable : Integrable f μ := f.continuous.integrable_of_hasCompactSupport f.hasCompactSupport"
  if (uniqueStarts (leaves protectedSyntax)).size != 10 || (uniqueStarts (leaves protectedSyntax true)).size != 9 then
    throw <| IO.userError "declaration modifier sensitivity check failed"

end MAAMSyntax
-- END MAAM_SHARED_SYNTAX

namespace MAAMExport

def refsJson (counts : MAAMSyntax.RefCounts) : Json :=
  Json.mkObj (counts.toList.map fun (n, k) => (n.toString, toJson k))

def progress (message : String) : IO Unit := do
  if let some path ← IO.getEnv "MAAM_PROGRESS_FILE" then
    IO.FS.writeFile path message

def matchesPrefix (text modulePrefix : String) : Bool :=
  text == modulePrefix || text.startsWith (modulePrefix ++ ".")

structure Config where
  moduleName : String := ""
  output : String := ""
  prefixes : List String := []
  targets : List String := []
  sourceRoot : Option String := none
  revision : Option String := none
  includeNonSafe : Bool := false
  selfCheck : Bool := false

def parseArgs : List String → Config → Except String Config
  | [], cfg => .ok cfg
  | "--module" :: value :: rest, cfg => parseArgs rest { cfg with moduleName := value }
  | "--output" :: value :: rest, cfg => parseArgs rest { cfg with output := value }
  | "--expand-prefix" :: value :: rest, cfg => parseArgs rest { cfg with prefixes := cfg.prefixes ++ [value] }
  | "--target" :: value :: rest, cfg => parseArgs rest { cfg with targets := cfg.targets ++ [value] }
  | "--source-root" :: value :: rest, cfg => parseArgs rest { cfg with sourceRoot := some value }
  | "--revision" :: value :: rest, cfg => parseArgs rest { cfg with revision := some value }
  | "--include-non-safe" :: rest, cfg => parseArgs rest { cfg with includeNonSafe := true }
  | "--self-check" :: rest, cfg => parseArgs rest { cfg with selfCheck := true }
  | _, _ =>
    .error "usage: Export.lean --module M --output FILE.jsonl [--expand-prefix P]... [--target DECL]... [--source-root DIR] [--revision REV] [--include-non-safe] [--self-check]"

def exportStream (env : Environment) (cfg : Config) : IO Unit := do
  let moduleNames := env.header.moduleNames.map Name.toString
  let scopedModules := moduleNames.map fun m => cfg.prefixes.any (matchesPrefix m)
  let isScoped := fun n => (env.getModuleIdxFor? n).any fun i => scopedModules[i.toNat]!

  let mut skippedUnsafe : Nat := 0
  let mut skippedCompilerUnsafeRec : Nat := 0
  let mut skippedOtherPartial : Nat := 0
  let mut roots : List Name := []

  if cfg.targets.isEmpty then
    for (n, info) in env.constants.toList do
      if isScoped n then
        if !cfg.includeNonSafe && MAAMSyntax.isNonSafe info then
          if info.isUnsafe then
            skippedUnsafe := skippedUnsafe + 1
          else if MAAMSyntax.isCompilerUnsafeRec n then
            skippedCompilerUnsafeRec := skippedCompilerUnsafeRec + 1
          else
            skippedOtherPartial := skippedOtherPartial + 1
        else
          roots := n :: roots
  else
    for rawTarget in cfg.targets do
      let n := rawTarget.toName
      let some info := env.find? n
        | throw <| IO.userError s!"unknown target declaration: {rawTarget}"
      if !cfg.includeNonSafe && MAAMSyntax.isNonSafe info then
        throw <| IO.userError s!"explicit target is non-safe (unsafe or partial): {rawTarget}; pass --include-non-safe to override"
      roots := n :: roots

  roots := roots.reverse
  if roots.isEmpty then
    throw <| IO.userError "no declarations match the requested module scope"
  let rootSet : Std.HashSet Name := roots.foldl (fun seen n => seen.insert n) {}
  progress s!"exporting; vertices=0; roots={roots.length}"
  let handle ← IO.FS.Handle.mk cfg.output .write
  let exporterCommit ← IO.getEnv "GITHUB_SHA"
  let primaryScope := cfg.prefixes.headD cfg.moduleName
  let scopeDescription :=
    if cfg.targets.isEmpty then primaryScope
    else "target dependency closure; not a representative comparison corpus"
  let primitivePolicy :=
    if cfg.includeNonSafe then
      "Sort and out-of-scope declarations only; non-safe declarations retained (--include-non-safe)"
    else
      "Sort and out-of-scope declarations only; non-safe (unsafe/partial) declarations excluded by default"
  let tokenPolicy :=
    if cfg.sourceRoot.isSome then
      "distinct original syntax-leaf starts; multi-form declValSimple/declValEqns/whereStructInst split; comments excluded; unsupported forms marked unsplit"
    else
      "source token parsing disabled (pass --source-root DIR to enable)"

  handle.putStrLn <| (Json.mkObj [
    ("record", toJson "metadata"),
    ("schema_version", toJson (2 : Nat)),
    ("corpus_id", toJson ("lean:" ++ cfg.moduleName)),
    ("length_basis", toJson "references"),
    ("expr_node_convention", toJson "alpha_dag_unique_nodes"),
    ("module", toJson cfg.moduleName),
    ("scope", toJson scopeDescription),
    ("expand_module_prefixes", toJson cfg.prefixes),
    ("targets", toJson cfg.targets),
    ("revision", toJson cfg.revision),
    ("exporter_commit", toJson exporterCommit),
    ("lean_version", toJson Lean.versionString),
    ("import_policy", toJson "initializers enabled; imported environment persistent until process exit"),
    ("primitive_policy", toJson primitivePolicy),
    ("non_safe_policy", toJson (if cfg.includeNonSafe then "included_non_safe" else "skipped_unsafe_and_partial")),
    ("skipped_non_safe", Json.mkObj [
      ("unsafe", toJson skippedUnsafe),
      ("compiler_unsafe_rec", toJson skippedCompilerUnsafeRec),
      ("other_partial", toJson skippedOtherPartial),
      ("total", toJson (skippedUnsafe + skippedCompilerUnsafeRec + skippedOtherPartial))]),
    ("token_policy", toJson tokenPolicy),
    ("root_count", toJson roots.length)]).compress

  let mut queue := roots.toArray
  let mut seen : Std.HashSet Name := {}
  let mut sources : Std.HashMap String MAAMSyntax.ParsedSource := {}
  let mut moduleUtf8Bytes : Std.HashMap String Nat := {}
  let mut moduleDeclTokenSum : Std.HashMap String Nat := {}
  let mut moduleDeclSpans : Std.HashMap String (Array (Nat × Nat)) := {}
  let mut namedSourceTotal : Nat := 0
  let mut splitOkTotal : Nat := 0
  let mut splitUnsplitTotal : Nat := 0
  let mut splitBreakdown : Std.HashMap String Nat := {}
  let mut done := 0

  while !queue.isEmpty do
    let name := queue.back!
    queue := queue.pop
    if seen.contains name then continue
    seen := seen.insert name
    if name == MAAMSyntax.sortName then
      handle.putStrLn <| (Json.mkObj [
        ("record", toJson "node"),
        ("name", toJson name.toString),
        ("kind", toJson "primitive"),
        ("module", toJson ""),
        ("unsafe", toJson false),
        ("partial", toJson false),
        ("partial_def", toJson false),
        ("compiler_internal", toJson false),
        ("admitted", toJson false),
        ("signature", Json.mkObj []),
        ("body", Json.null),
        ("signature_dag_nodes", toJson (0 : Nat)),
        ("body_dag_nodes", Json.null),
        ("source", Json.mkObj [("status", toJson "primitive")])]).compress
      continue
    let some info := env.find? name
      | throw <| IO.userError s!"unknown declaration: {name}"
    let moduleName := (env.getModuleIdxFor? name).map (fun i => moduleNames[i.toNat]!) |>.getD ""
    let inExpansion := isScoped name || rootSet.contains name
    if inExpansion && !cfg.includeNonSafe && MAAMSyntax.isNonSafe info then
      throw <| IO.userError s!"safe declaration unexpectedly depended on non-safe constant: {name}"
    let primitive := !inExpansion
    let sig := if primitive then ({} : MAAMSyntax.RefCounts) else MAAMSyntax.collectRefCounts info.type
    let bodyVal := if primitive then none else info.value? (allowOpaque := true)
    let body := bodyVal.map MAAMSyntax.collectRefCounts
    let sigDag := if primitive then none else some (MAAMSyntax.alphaExprDagStats info.type)
    let bodyDag := bodyVal.map MAAMSyntax.alphaExprDagStats
    for (dep, _) in sig.toList do queue := queue.push dep
    if let some refs := body then
      for (dep, _) in refs.toList do queue := queue.push dep

    let mut sourceJson := Json.mkObj [("status", toJson (if primitive then "primitive" else "skipped"))]
    let mut topDeclTok : Json := Json.null
    let mut topSigTok : Json := Json.null
    let mut topBodyTok : Json := Json.null
    let mut topSplitStatus : Json := Json.null
    if !primitive then
      if let some sourceRoot := cfg.sourceRoot then
        if !(sources.contains moduleName) then
          let path := System.FilePath.mk sourceRoot / ((moduleName.replace "." "/") ++ ".lean")
          if ← path.pathExists then
            let text ← IO.FS.readFile path
            moduleUtf8Bytes := moduleUtf8Bytes.insert moduleName text.utf8ByteSize
            sources := sources.insert moduleName (← MAAMSyntax.parseSource env path.toString text (strict := false))
          else
            moduleUtf8Bytes := moduleUtf8Bytes.insert moduleName 0
            sources := sources.insert moduleName
              { map := FileMap.ofString "", commands := #[], headerStarts := #[], commandStarts := #[],
                starts := #[], coreStarts := #[], contextError := some "source_file_missing" }
        let splitRes := MAAMSyntax.inspectDeclSource env name (sources[moduleName]!)
        sourceJson := MAAMSyntax.declSplitToSourceJson splitRes
        topSplitStatus := toJson splitRes.splitStatus
        if let some t := splitRes.declarationTokens then
          topDeclTok := toJson t
          if splitRes.status == "named_source" then
            moduleDeclTokenSum := moduleDeclTokenSum.insert moduleName (moduleDeclTokenSum.getD moduleName 0 + t)
        if splitRes.status == "named_source" then
          if let (some sb, some eb) := (splitRes.startByte, splitRes.endByte) then
            moduleDeclSpans := moduleDeclSpans.insert moduleName ((moduleDeclSpans.getD moduleName #[]).push (sb, eb))
        if let some s := splitRes.signatureTokens then topSigTok := toJson s
        if let some b := splitRes.bodyTokens then topBodyTok := toJson b
        if splitRes.status == "named_source" then
          namedSourceTotal := namedSourceTotal + 1
          splitBreakdown := splitBreakdown.insert splitRes.splitStatus (splitBreakdown.getD splitRes.splitStatus 0 + 1)
          if splitRes.signatureTokens.isSome && splitRes.bodyTokens.isSome then
            splitOkTotal := splitOkTotal + 1
          else
            splitUnsplitTotal := splitUnsplitTotal + 1

    let admitted := MAAMSyntax.isSorryName name
    let partialDef := if primitive then false else MAAMSyntax.isPartialDefStub env name info
    let compilerInternal := if primitive then false else MAAMSyntax.isCompilerInternal name
    let mut nodeFields : List (String × Json) := [
      ("record", toJson "node"),
      ("name", toJson name.toString),
      ("kind", toJson (if primitive then "primitive" else MAAMSyntax.kindOf info)),
      ("module", toJson moduleName),
      ("unsafe", toJson info.isUnsafe),
      ("partial", toJson info.isPartial),
      ("partial_def", toJson partialDef),
      ("compiler_internal", toJson compilerInternal),
      ("admitted", toJson admitted),
      ("signature", refsJson sig),
      ("body", body.map refsJson |>.getD Json.null),
      ("signature_dag_nodes", sigDag.map (fun d => toJson d.uniqueNodes) |>.getD (toJson (0 : Nat))),
      ("body_dag_nodes", bodyDag.map (fun d => toJson d.uniqueNodes) |>.getD Json.null),
      ("body_compound_dag_nodes", bodyDag.map (fun d => toJson d.compoundUniqueNodes) |>.getD Json.null),
      ("body_tree_to_dag_log2", bodyDag.map (fun d => toJson d.treeToDagLog2) |>.getD Json.null),
      ("body_compound_tree_to_dag_log2", bodyDag.map (fun d => toJson d.compoundTreeToDagLog2) |>.getD Json.null),
      ("source", sourceJson)
    ]
    if !topDeclTok.isNull then
      nodeFields := nodeFields ++ [("declaration_tokens", topDeclTok)]
    if !topSigTok.isNull then
      nodeFields := nodeFields ++ [("signature_tokens", topSigTok)]
    if !topBodyTok.isNull then
      nodeFields := nodeFields ++ [("body_tokens", topBodyTok)]
    if !topSplitStatus.isNull then
      nodeFields := nodeFields ++ [("split_status", topSplitStatus)]
    handle.putStrLn <| (Json.mkObj nodeFields).compress
    done := done + 1
    if done % 1000 == 0 then progress s!"exporting; vertices={seen.size}; modules={sources.size}"
    if done % 25000 == 0 then IO.eprintln s!"Exported {done} declarations"

  -- Emit final non-node summary line (ignored by node-only readers, consumed by v2 tooling).
  let mut modSummaries : Array Json := #[]
  for (mod, ps) in sources.toList.mergeSort (fun a b => a.1 < b.1) do
    let cmdToks := ps.commandStarts.size
    let declSum := moduleDeclTokenSum.getD mod 0
    let covered := MAAMSyntax.countCoveredTokens ps.commandStarts (moduleDeclSpans.getD mod #[])
    let unattr := cmdToks - covered
    modSummaries := modSummaries.push <| Json.mkObj [
      ("module", toJson mod),
      ("source_utf8_bytes", toJson (moduleUtf8Bytes.getD mod 0)),
      ("source_tokens", toJson ps.starts.size),
      ("header_tokens", toJson ps.headerStarts.size),
      ("module_code_tokens", toJson cmdToks),
      ("covered_declaration_tokens", toJson covered),
      ("named_declaration_tokens_sum", toJson declSum),
      ("unattributed_module_tokens", toJson unattr)]
  let splitRatio : Float :=
    if namedSourceTotal == 0 then 1.0
    else Float.ofNat splitOkTotal / Float.ofNat namedSourceTotal
  handle.putStrLn <| (Json.mkObj [
    ("record", toJson "summary"),
    ("vertices_exported", toJson seen.size),
    ("split_coverage", Json.mkObj [
      ("named_source", toJson namedSourceTotal),
      ("split_ok", toJson splitOkTotal),
      ("unsplit", toJson splitUnsplitTotal),
      ("split_ratio", toJson splitRatio),
      ("breakdown", Json.mkObj (splitBreakdown.toList.map fun (k, v) => (k, toJson v)))]),
    ("modules", Json.arr modSummaries)]).compress

  handle.flush
  progress s!"complete; vertices={seen.size}; modules={sources.size}"
  IO.eprintln s!"Finished: {seen.size} vertices; {sources.size} source modules"

end MAAMExport

unsafe def main (args : List String) : IO UInt32 := do
  let cfg ← match MAAMExport.parseArgs args {} with
    | .ok value => pure value
    | .error message => throw <| IO.userError message
  if cfg.moduleName.isEmpty || cfg.output.isEmpty then
    throw <| IO.userError "--module and --output are required"
  let cfg := if cfg.prefixes.isEmpty then { cfg with prefixes := [cfg.moduleName] } else cfg
  initSearchPath (← findSysroot)
  enableInitializersExecution
  MAAMExport.progress "importing environment"
  let env ← importModules #[{ module := cfg.moduleName.toName }] {} (leakEnv := true) (loadExts := true)
  if cfg.selfCheck then
    MAAMExport.progress "environment loaded; checking shared syntax and alpha-DAG invariants"
    MAAMSyntax.runSelfChecks env
  MAAMExport.exportStream env cfg
  return 0

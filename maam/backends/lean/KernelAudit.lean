/- Unified Lean 4 kernel auditor for MAAM.
   Uses linear-time strict alpha-normalized DAG-deduplicated Expr node counting
   and 3-tier stratified axiom classification across all modes:
   - Controlled isolated package/migration audits (allowedModules, targets, sources, strictAxioms)
   - Charged-module declaration inventories including compiler auxiliaries (inventoryModules)
   - External multi-repo Lake cross-paper dependency & axiom audits (paperPrefixes, packagePrefixes)
   Shares `MAAMSyntax` verbatim with `maam/Export.lean`. -/
import Lean

open Lean
set_option maxRecDepth 10000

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

namespace MAAMKernelAudit

structure Target where
  name : String
  expected : String

structure SourceFile where
  moduleName : String
  path : String

structure Config where
  moduleNames : List String
  allowedModules : List String
  auditedModules : List String
  paperPrefixes : List String
  packagePrefixes : List String
  packageModules : List String
  requiredDeclarations : List String
  allowedCoreAxioms : List String
  declaredAssumptionAxioms : List String
  declaredAssumptionPrefixes : List String
  strictAxioms : Bool
  targets : List Target
  sources : List SourceFile
  inventoryModules : List String

def getStrList (obj : Json) (key : String) (default : List String := []) : Except String (List String) :=
  match obj.getObjVal? key with
  | .error _ => .ok default
  | .ok .null => .ok default
  | .ok val => fromJson? val

def getBoolField (obj : Json) (key : String) (default : Bool := false) : Except String Bool :=
  match obj.getObjVal? key with
  | .error _ => .ok default
  | .ok .null => .ok default
  | .ok val => fromJson? val

def parseTargets (obj : Json) : Except String (List Target) := do
  match obj.getObjVal? "targets" with
  | .error _ | .ok .null => return []
  | .ok (.arr items) =>
    let mut out : List Target := []
    for item in items do
      let name : String ← item.getObjValAs? String "name"
      let expected : String ← item.getObjValAs? String "expected"
      out := out ++ [{ name := name, expected := expected }]
    return out
  | .ok _ => throw "targets must be a JSON array"

def parseSources (obj : Json) : Except String (List SourceFile) := do
  match obj.getObjVal? "sources" with
  | .error _ | .ok .null => return []
  | .ok (.arr items) =>
    let mut out : List SourceFile := []
    for item in items do
      let moduleName : String ← item.getObjValAs? String "moduleName"
      let path : String ← item.getObjValAs? String "path"
      out := out ++ [{ moduleName := moduleName, path := path }]
    return out
  | .ok _ => throw "sources must be a JSON array"

def parseConfig (obj : Json) : Except String Config := do
  let mods ← getStrList obj "moduleNames" []
  let moduleNames ←
    if !mods.isEmpty then pure mods
    else
      match obj.getObjValAs? String "moduleName" with
      | .ok m => pure [m]
      | .error _ =>
        match obj.getObjValAs? String "module" with
        | .ok m => pure [m]
        | .error _ => throw "expected moduleNames or module in audit config"
  let allowedModules ← getStrList obj "allowedModules" []
  let auditedModules ← getStrList obj "auditedModules" []
  let paperPrefixes ← getStrList obj "paperPrefixes" []
  let packagePrefixes ← getStrList obj "packagePrefixes" []
  let packageModules ← getStrList obj "packageModules" []
  let requiredDeclarations ← getStrList obj "requiredDeclarations" []
  let allowedCoreAxioms ← getStrList obj "allowedCoreAxioms" ["propext", "Quot.sound", "Classical.choice"]
  let declaredAssumptionAxioms ← getStrList obj "declaredAssumptionAxioms" []
  let declaredAssumptionPrefixes ← getStrList obj "declaredAssumptionPrefixes" []
  let strictAxioms ← getBoolField obj "strictAxioms" false
  let targets ← parseTargets obj
  let sources ← parseSources obj
  let inventoryModules ← getStrList obj "inventoryModules" []
  return {
    moduleNames,
    allowedModules,
    auditedModules,
    paperPrefixes,
    packagePrefixes,
    packageModules,
    requiredDeclarations,
    allowedCoreAxioms,
    declaredAssumptionAxioms,
    declaredAssumptionPrefixes,
    strictAxioms,
    targets,
    sources,
    inventoryModules,
  }

def prefixMatches (text pref : String) : Bool :=
  text == pref || text.startsWith (pref ++ ".")

def matchesAnyPrefix (text : String) (prefixes : List String) : Bool :=
  prefixes.any (prefixMatches text)

def moduleOf (env : Environment) (name : Name) : String :=
  match env.getModuleIdxFor? name with
  | some idx => (env.header.moduleNames.getD idx.toNat Name.anonymous).toString
  | none => ""

def isUserDecl (name : Name) : Bool :=
  !(MAAMSyntax.isCompilerInternal name)

def strictTargetSplit (env : Environment) (name : Name) (source : MAAMSyntax.ParsedSource) : IO Json := do
  let res := MAAMSyntax.inspectDeclSource env name source
  if res.status == "no_declaration_range" then
    throw <| IO.userError s!"no source range for {name}"
  if let some err := res.error then
    throw <| IO.userError s!"source split failed for {name}: {err}"
  match res.signatureTokens, res.bodyTokens, res.declarationTokens, res.separatorTokens with
  | some sigN, some bodyN, some declN, some sepN =>
    return Json.mkObj [
      ("status", toJson res.splitStatus),
      ("signature_tokens", toJson sigN),
      ("body_tokens", toJson bodyN),
      ("declaration_tokens", toJson declN),
      ("separator_tokens", toJson sepN)]
  | _, _, _, _ =>
    throw <| IO.userError s!"source split unsupported for target declaration: {name} (status={res.splitStatus})"

def isDeclaredAssumption (cfg : Config) (axName modName : String) : Bool :=
  cfg.declaredAssumptionAxioms.contains axName ||
  matchesAnyPrefix axName cfg.declaredAssumptionPrefixes ||
  matchesAnyPrefix modName cfg.declaredAssumptionPrefixes

def audit (env : Environment) (cfg : Config) : IO Json := do
  let importedModules := env.header.moduleNames.toList.map Name.toString

  -- 1. Optional strict import whitelist & required-module/declaration checks.
  if !cfg.allowedModules.isEmpty then
    for mod in importedModules do
      if !(cfg.allowedModules.any (prefixMatches mod)) then
        throw <| IO.userError s!"forbidden imported module: {mod}"
  for mod in cfg.auditedModules do
    if !(importedModules.contains mod) then
      throw <| IO.userError s!"experiment module not imported by entry: {mod}"
  for declaration in cfg.requiredDeclarations do
    let name := declaration.toName
    let okMod := cfg.packageModules.isEmpty || cfg.packageModules.contains (moduleOf env name)
    if (env.find? name).isNone || !okMod then
      throw <| IO.userError s!"missing package declaration: {declaration}"

  -- 2. Optional source-file token parsing (done before declaration loop so paperDecls get split info).
  let mut parsed : Std.HashMap String MAAMSyntax.ParsedSource := {}
  let mut sourceUtf8Map : Std.HashMap String Nat := {}
  for source in cfg.sources do
    let text ← IO.FS.readFile source.path
    let data ← MAAMSyntax.parseSource env source.path text (strict := true)
    parsed := parsed.insert source.moduleName data
    sourceUtf8Map := sourceUtf8Map.insert source.moduleName text.utf8ByteSize

  -- 3. Seed transitive dependency closure & optional paper-prefix declaration analysis.
  let mut queue : Array Name := #[]
  let mut paperDecls : Array Json := #[]
  let mut paperDeclCount : Nat := 0
  let mut paperTheoremCount : Nat := 0
  let mut paperExprNodes : Nat := 0
  let mut directPackageDecls : Std.HashSet Name := {}
  let mut directPackageModules : Std.HashSet String := {}
  let mut modDeclTokenSum : Std.HashMap String Nat := {}
  let mut modDeclSpans : Std.HashMap String (Array (Nat × Nat)) := {}
  let mut modDagNodes : Std.HashMap String Nat := {}
  let mut modNamedCount : Std.HashMap String Nat := {}
  let mut modSplitOkCount : Std.HashMap String Nat := {}
  let mut modUnsplitCount : Std.HashMap String Nat := {}

  for (name, info) in env.constants.toList do
    let mod := moduleOf env name
    let trackedMod :=
      parsed.contains mod ||
      cfg.auditedModules.contains mod ||
      (!cfg.paperPrefixes.isEmpty && matchesAnyPrefix mod cfg.paperPrefixes) ||
      (!cfg.packagePrefixes.isEmpty && matchesAnyPrefix mod cfg.packagePrefixes)
    let mut cachedSigStats : Option MAAMSyntax.AlphaDagStats := none
    let mut cachedValStats : Option MAAMSyntax.AlphaDagStats := none
    if trackedMod && !MAAMSyntax.isNonSafe info then
      let sigStats := MAAMSyntax.alphaExprDagStats info.type
      let valStatsOpt := (info.value? (allowOpaque := true)).map MAAMSyntax.alphaExprDagStats
      let valNodes := valStatsOpt.map (·.uniqueNodes) |>.getD 0
      cachedSigStats := some sigStats
      cachedValStats := valStatsOpt
      modDagNodes := modDagNodes.insert mod (modDagNodes.getD mod 0 + sigStats.uniqueNodes + valNodes)
    if cfg.auditedModules.contains mod then
      if !(info.isPartial && MAAMSyntax.isCompilerUnsafeRec name) then
        queue := queue.push name
    if !cfg.paperPrefixes.isEmpty && matchesAnyPrefix mod cfg.paperPrefixes then
      if info.isPartial && MAAMSyntax.isCompilerUnsafeRec name then
        continue
      if info.isUnsafe then
        queue := queue.push name
      if isUserDecl name then
        queue := queue.push name
        let sigStats := cachedSigStats.getD (MAAMSyntax.alphaExprDagStats info.type)
        let valStatsOpt :=
          if cachedSigStats.isSome then cachedValStats
          else (info.value? (allowOpaque := true)).map MAAMSyntax.alphaExprDagStats
        let valNodes := valStatsOpt.map (·.uniqueNodes) |>.getD 0
        let valRefs := valStatsOpt.map (·.directConsts) |>.getD []
        let mut pkgRefs : Std.HashSet Name := {}
        for ref in sigStats.directConsts ++ valRefs do
          let refMod := moduleOf env ref
          if matchesAnyPrefix refMod cfg.packagePrefixes then
            pkgRefs := pkgRefs.insert ref
            directPackageDecls := directPackageDecls.insert ref
            directPackageModules := directPackageModules.insert refMod
        paperDeclCount := paperDeclCount + 1
        if MAAMSyntax.kindOf info == "theorem" then paperTheoremCount := paperTheoremCount + 1
        paperExprNodes := paperExprNodes + sigStats.uniqueNodes + valNodes
        let partialDef := MAAMSyntax.isPartialDefStub env name info
        let mut declFields : List (String × Json) := [
          ("name", toJson (MAAMSyntax.displayDeclName name)),
          ("module", toJson mod),
          ("kind", toJson (MAAMSyntax.kindOf info)),
          ("partial_def", toJson partialDef),
          ("compiler_internal", toJson false),
          ("signature_expr_nodes", toJson sigStats.uniqueNodes),
          ("value_expr_nodes", toJson valNodes),
          ("value_compound_expr_nodes", valStatsOpt.map (fun s => toJson s.compoundUniqueNodes) |>.getD (toJson (0 : Nat))),
          ("value_tree_to_dag_log2", valStatsOpt.map (fun s => toJson s.treeToDagLog2) |>.getD (toJson (0.0 : Float))),
          ("value_compound_tree_to_dag_log2", valStatsOpt.map (fun s => toJson s.compoundTreeToDagLog2) |>.getD (toJson (0.0 : Float))),
          ("direct_package_dependencies", toJson (pkgRefs.toList.map MAAMSyntax.displayDeclName |>.mergeSort (· < ·)))]
        if let some ps := parsed.get? mod then
          let splitRes := MAAMSyntax.inspectDeclSource env name ps
          declFields := declFields ++ [("source", MAAMSyntax.declSplitToSourceJson splitRes)]
          if splitRes.status == "named_source" then
            modNamedCount := modNamedCount.insert mod (modNamedCount.getD mod 0 + 1)
            if let some dt := splitRes.declarationTokens then
              modDeclTokenSum := modDeclTokenSum.insert mod (modDeclTokenSum.getD mod 0 + dt)
            if let (some sb, some eb) := (splitRes.startByte, splitRes.endByte) then
              modDeclSpans := modDeclSpans.insert mod ((modDeclSpans.getD mod #[]).push (sb, eb))
            if splitRes.signatureTokens.isSome && splitRes.bodyTokens.isSome then
              modSplitOkCount := modSplitOkCount.insert mod (modSplitOkCount.getD mod 0 + 1)
            else
              modUnsplitCount := modUnsplitCount.insert mod (modUnsplitCount.getD mod 0 + 1)
        paperDecls := paperDecls.push (Json.mkObj declFields)

  for target in cfg.targets do
    queue := queue.push target.name.toName |>.push target.expected.toName

  -- 4. Transitive closure walk with stratified 3-tier axiom classification.
  let mut seen : Std.HashSet Name := {}
  let mut coreAxioms : Std.HashSet String := {}
  let mut declaredAssumptions : Std.HashSet String := {}
  let mut assumptionDetails : Array Json := #[]
  let mut untrackedOrSorry : Std.HashSet String := {}
  let mut transitivePackageModules : Std.HashSet String := {}
  let mut transitivePackageDecls : Std.HashSet String := {}
  let mut unsafeDeps : Std.HashSet String := {}

  while !queue.isEmpty do
    let name := queue.back!
    queue := queue.pop
    if seen.contains name then continue
    seen := seen.insert name
    let some info := env.find? name
      | if cfg.strictAxioms then throw <| IO.userError s!"missing dependency: {name}" else continue
    let mod := moduleOf env name
    if !cfg.packagePrefixes.isEmpty && matchesAnyPrefix mod cfg.packagePrefixes then
      transitivePackageModules := transitivePackageModules.insert mod
      if isUserDecl name then
        transitivePackageDecls := transitivePackageDecls.insert (MAAMSyntax.displayDeclName name)
    if info.isUnsafe then
      if cfg.strictAxioms then
        throw <| IO.userError s!"unsafe dependency: {name}"
      unsafeDeps := unsafeDeps.insert name.toString
    match info with
    | .axiomInfo _ =>
      let axStr := name.toString
      if MAAMSyntax.isSorryName name then
        if cfg.strictAxioms then
          throw <| IO.userError s!"forbidden axiom: {axStr}"
        untrackedOrSorry := untrackedOrSorry.insert axStr
      else if cfg.allowedCoreAxioms.contains axStr then
        coreAxioms := coreAxioms.insert axStr
      else if isDeclaredAssumption cfg axStr mod then
        if !declaredAssumptions.contains axStr then
          declaredAssumptions := declaredAssumptions.insert axStr
          assumptionDetails := assumptionDetails.push <| Json.mkObj [
            ("name", toJson axStr),
            ("module", toJson mod)]
      else
        if cfg.strictAxioms then
          throw <| IO.userError s!"forbidden axiom: {axStr}"
        untrackedOrSorry := untrackedOrSorry.insert axStr
    | _ => pure ()
    queue := queue ++ (MAAMSyntax.collectDirectConsts info.type).toArray
    if let some value := info.value? (allowOpaque := true) then
      queue := queue ++ (MAAMSyntax.collectDirectConsts value).toArray

  -- 5. Emit per-source module-level token accounting (with unattributed token delta & split coverage).
  let mut files : Array Json := #[]
  for source in cfg.sources do
    let data := parsed[source.moduleName]!
    let mod := source.moduleName
    let cmdToks := data.commandStarts.size
    let declSum := modDeclTokenSum.getD mod 0
    let covered := MAAMSyntax.countCoveredTokens data.commandStarts (modDeclSpans.getD mod #[])
    let unattr := cmdToks - covered
    let namedC := modNamedCount.getD mod 0
    let okC := modSplitOkCount.getD mod 0
    let unsplitC := modUnsplitCount.getD mod 0
    let ratio : Float := if namedC == 0 then 1.0 else Float.ofNat okC / Float.ofNat namedC
    files := files.push <| Json.mkObj [
      ("module", toJson mod),
      ("source_tokens", toJson data.starts.size),
      ("header_tokens", toJson data.headerStarts.size),
      ("module_code_tokens", toJson cmdToks),
      ("covered_declaration_tokens", toJson covered),
      ("named_declaration_tokens_sum", toJson declSum),
      ("unattributed_module_tokens", toJson unattr),
      ("alpha_kernel_dag_nodes", toJson (modDagNodes.getD mod 0)),
      ("source_utf8_bytes", toJson (sourceUtf8Map.getD mod 0)),
      ("split_coverage", Json.mkObj [
        ("named_source", toJson namedC),
        ("split_ok", toJson okC),
        ("unsplit", toJson unsplitC),
        ("split_ratio", toJson ratio)])]

  -- 6. Optional target theorem equivalence & proof-size audit.
  let mut targetsJson : Array Json := #[]
  for target in cfg.targets do
    let some info := env.find? target.name.toName
      | throw <| IO.userError s!"unknown target: {target.name}"
    match info with
    | .thmInfo _ => pure ()
    | _ => throw <| IO.userError s!"target is not a theorem: {target.name}"
    let some expected := env.find? target.expected.toName
      | throw <| IO.userError s!"unknown expected proposition: {target.expected}"
    if !expected.levelParams.isEmpty then
      throw <| IO.userError "reference protocol requires a monomorphic goal declaration"
    let check : MetaM Bool := do
      if !(← Meta.isProp (mkConst target.expected.toName)) then return false
      Meta.isDefEq info.type (mkConst target.expected.toName)
    let (same, _, _) ← check.toIO
      { fileName := "<kernel-goal-check>", fileMap := default } { env }
    if !same then throw <| IO.userError s!"target proposition changed: {target.name}"
    let sigStats := MAAMSyntax.alphaExprDagStats info.type
    let some value := info.value? (allowOpaque := true)
      | throw <| IO.userError s!"theorem has no proof: {target.name}"
    let bodyStats := MAAMSyntax.alphaExprDagStats value
    let mod := moduleOf env target.name.toName
    let sourceJson ←
      if cfg.sources.isEmpty then
        pure Json.null
      else
        match parsed.get? mod with
        | some source => strictTargetSplit env target.name.toName source
        | none => throw <| IO.userError s!"missing target source: {mod}"
    targetsJson := targetsJson.push <| Json.mkObj [
      ("name", toJson target.name),
      ("expected", toJson target.expected),
      ("goal_preserved", toJson true),
      ("signature_expr_nodes", toJson sigStats.uniqueNodes),
      ("proof_expr_nodes", toJson bodyStats.uniqueNodes),
      ("proof_compound_expr_nodes", toJson bodyStats.compoundUniqueNodes),
      ("proof_tree_to_dag_log2", toJson bodyStats.treeToDagLog2),
      ("proof_compound_tree_to_dag_log2", toJson bodyStats.compoundTreeToDagLog2),
      ("direct_proof_dependencies", toJson (bodyStats.directConsts.map Name.toString |>.mergeSort (· < ·))),
      ("source", sourceJson)]

  -- 7. Optional full charged-module inventory (skipping compiler `_unsafe_rec` stubs).
  let mut inventoryJson : Array Json := #[]
  for mod in cfg.inventoryModules do
    if !(importedModules.contains mod) then
      throw <| IO.userError s!"charged module not imported: {mod}"
    let entries := env.constants.toList.filter (fun entry =>
        moduleOf env entry.1 == mod && !(entry.2.isPartial && MAAMSyntax.isCompilerUnsafeRec entry.1))
      |>.mergeSort (fun a b => a.1.toString < b.1.toString)
    if entries.isEmpty then
      throw <| IO.userError s!"charged module has no declarations: {mod}"
    let mut declarations : Array Json := #[]
    let mut total := 0
    for (name, info) in entries do
      if info.isUnsafe then
        throw <| IO.userError s!"unsafe inventory declaration: {name}"
      if MAAMSyntax.kindOf info == "axiom" then
        throw <| IO.userError s!"axiom in charged inventory: {name}"
      let sigStats := MAAMSyntax.alphaExprDagStats info.type
      let valStatsOpt := (info.value? (allowOpaque := true)).map MAAMSyntax.alphaExprDagStats
      let valNodes := valStatsOpt.map (·.uniqueNodes) |>.getD 0
      let valRefs := valStatsOpt.map (·.directConsts) |>.getD []
      total := total + sigStats.uniqueNodes + valNodes
      let depSet : Std.HashSet Name := (sigStats.directConsts ++ valRefs).foldl (fun acc dep => acc.insert dep) {}
      declarations := declarations.push <| Json.mkObj [
        ("name", toJson name.toString),
        ("kind", toJson (MAAMSyntax.kindOf info)),
        ("partial_def", toJson (MAAMSyntax.isPartialDefStub env name info)),
        ("compiler_internal", toJson (MAAMSyntax.isCompilerInternal name)),
        ("signature_expr_nodes", toJson sigStats.uniqueNodes),
        ("value_expr_nodes", toJson valNodes),
        ("direct_dependencies", toJson (depSet.toList.map Name.toString |>.mergeSort (· < ·)))]
    inventoryJson := inventoryJson.push <| Json.mkObj [
      ("module", toJson mod),
      ("expr_nodes", toJson total),
      ("declaration_count", toJson declarations.size),
      ("declarations", Json.arr declarations)]

  let cleanKernel := untrackedOrSorry.isEmpty && unsafeDeps.isEmpty
  let flatAxioms := (coreAxioms.toList ++ declaredAssumptions.toList).mergeSort (· < ·)
  let primaryModule := cfg.moduleNames.headD ""
  return Json.mkObj [
    ("schema_version", toJson (2 : Nat)),
    ("lean_version", toJson Lean.versionString),
    ("module", toJson primaryModule),
    ("entry_modules", toJson cfg.moduleNames),
    ("imported_modules", toJson (importedModules.mergeSort (· < ·))),
    ("expr_node_convention", toJson "alpha_dag_unique_nodes"),
    ("audited_declarations", toJson seen.size),
    ("audited_closure_declarations", toJson seen.size),
    ("package_declarations", toJson cfg.requiredDeclarations),
    ("axioms_used", toJson flatAxioms),
    ("axioms", Json.mkObj [
      ("core_axioms", toJson (coreAxioms.toList.mergeSort (· < ·))),
      ("declared_assumption_axioms", toJson (declaredAssumptions.toList.mergeSort (· < ·))),
      ("declared_assumption_details", Json.arr assumptionDetails),
      ("untracked_or_sorry_axioms", toJson (untrackedOrSorry.toList.mergeSort (· < ·))),
      ("unsafe_dependencies", toJson (unsafeDeps.toList.mergeSort (· < ·))),
      ("clean_kernel_axioms", toJson cleanKernel),
      ("unconditional_core_only", toJson (cleanKernel && declaredAssumptions.isEmpty))]),
    ("targets", Json.arr targetsJson),
    ("sources", Json.arr files),
    ("modules", Json.arr inventoryJson),
    ("paper_declaration_count", toJson paperDeclCount),
    ("paper_theorem_count", toJson paperTheoremCount),
    ("paper_expr_nodes", toJson paperExprNodes),
    ("module_alpha_dag_nodes", Json.mkObj (
      (modDagNodes.toList.mergeSort (fun a b => a.1 < b.1)).map fun (m, n) => (m, toJson n))),
    ("direct_package_modules", toJson (directPackageModules.toList.mergeSort (· < ·))),
    ("direct_package_declarations", toJson (directPackageDecls.toList.map MAAMSyntax.displayDeclName |>.mergeSort (· < ·))),
    ("transitive_package_modules", toJson (transitivePackageModules.toList.mergeSort (· < ·))),
    ("transitive_package_declarations", toJson (transitivePackageDecls.toList.mergeSort (· < ·))),
    ("declarations", Json.arr paperDecls),
    ("verification", toJson "lean_kernel_dag_audit")]

end MAAMKernelAudit

unsafe def main (args : List String) : IO UInt32 := do
  if args == ["--self-check"] then
    initSearchPath (← findSysroot)
    enableInitializersExecution
    let env ← importModules #[{ module := `Init }] {} (leakEnv := true) (loadExts := true)
    MAAMSyntax.runSelfChecks env
    IO.println "KernelAudit shared self-checks passed"
    return 0
  let [input, output] := args
    | throw <| IO.userError "usage: KernelAudit.lean INPUT_JSON OUTPUT_JSON | --self-check"
  let config ← IO.ofExcept <| Json.parse (← IO.FS.readFile input)
  let cfg ← IO.ofExcept (MAAMKernelAudit.parseConfig config)
  if cfg.moduleNames.isEmpty then
    throw <| IO.userError "moduleNames must be nonempty"
  initSearchPath (← findSysroot)
  enableInitializersExecution
  let imports := cfg.moduleNames.toArray.map (fun m => { module := m.toName : Import })
  let env ← importModules imports {} (leakEnv := true) (loadExts := true)
  let result ← MAAMKernelAudit.audit env cfg
  IO.FS.writeFile output result.pretty
  return 0

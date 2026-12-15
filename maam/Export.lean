/- Unified streaming JSONL corpus exporter for Lean 4.
   Counts const and Sort reference multiplicities in linear time over shared Expr DAGs
   (following ABFM 2603.20396 §3.1). Optionally replays parser context to measure whole-
   declaration source tokens when `--source-root` is provided. -/
import Lean

open Lean
set_option maxRecDepth 1000000
set_option maxHeartbeats 0

namespace MAAMExport

abbrev Counts := Std.HashMap Name Nat
def sortName : Name := Name.mkSimple "@Sort"

def bump (counts : Counts) (name : Name) : Counts :=
  counts.insert name (counts.getD name 0 + 1)

partial def collectTree (e : Expr) (acc : Counts := {}) : Counts :=
  match e with
  | .const n _ => bump acc n
  | .sort _ => bump acc sortName
  | .app f x => collectTree x (collectTree f acc)
  | .lam _ t b _ | .forallE _ t b _ => collectTree b (collectTree t acc)
  | .letE _ t v b _ => collectTree b (collectTree v (collectTree t acc))
  | .mdata _ x | .proj _ _ x => collectTree x acc
  | _ => acc

def children : Expr → Array Expr
  | .app f x => #[f, x]
  | .lam _ t b _ | .forallE _ t b _ => #[t, b]
  | .letE _ t v b _ => #[t, v, b]
  | .mdata _ x | .proj _ _ x => #[x]
  | _ => #[]

def collectShared (root : Expr) : Counts := Id.run do
  -- Structural equality includes metadata wrappers: using Expr.eqv here could
  -- identify a wrapper with its child and create a spurious self-edge.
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
      for child in children e do pending := pending.push (child, false)
  let mut multiplicity : Std.HashMap ExprStructEq Nat := ({} : Std.HashMap ExprStructEq Nat).insert ⟨root⟩ 1
  let mut result : Counts := {}
  for e in order.reverse do
    let count := multiplicity.getD ⟨e⟩ 0
    match e with
    | .const name _ => result := result.insert name (result.getD name 0 + count)
    | .sort _ => result := result.insert sortName (result.getD sortName 0 + count)
    | _ =>
      for child in children e do
        let key : ExprStructEq := ⟨child⟩
        multiplicity := multiplicity.insert key (multiplicity.getD key 0 + count)
  return result

def collect (root : Expr) : Counts := Id.run do
  -- Most declarations are small. Bound the ordinary tree walk so a compact
  -- shared Expr cannot require exponentially many physical visits.
  let mut pending := #[root]
  let mut result : Counts := {}
  let mut steps := 0
  while !pending.isEmpty && steps < 4096 do
    let e := pending.back!
    pending := pending.pop
    steps := steps + 1
    match e with
    | .const name _ => result := bump result name
    | .sort _ => result := bump result sortName
    | _ =>
      for child in children e do pending := pending.push child
  return if pending.isEmpty then result else collectShared root

def checkCounts : IO Unit := do
  let leaf := Expr.const `MAAMCountingTest.leaf []
  let sortExpr := Expr.sort .zero
  let sample := Expr.letE `x sortExpr (Expr.app leaf (Expr.mdata {} leaf))
    (Expr.lam `y sortExpr (Expr.forallE `z sortExpr (Expr.proj `Ignored 0 leaf) .default) .default) false
  let same (a b : Counts) := a.size == b.size && a.toList.all (fun (n, k) => b.getD n 0 == k)
  if !(same (collectTree sample) (collectShared sample)) || !(same (collectTree sample) (collect sample)) then
    throw <| IO.userError "shared-expression reference counts disagree with the paper's tree walk"
  let counts := collect sample
  if counts.getD `MAAMCountingTest.leaf 0 != 3 || counts.getD sortName 0 != 3 || counts.size != 2 then
    throw <| IO.userError "expression constructor occurrence check failed"
  let mut shared := leaf
  for _ in [:80] do shared := Expr.app shared shared
  let counts := collect shared
  if counts.size != 1 || counts.getD `MAAMCountingTest.leaf 0 != (2 : Nat)^80 then
    throw <| IO.userError "shared-expression stress check failed"
  IO.eprintln "Expression occurrence checks passed, including an 81-node DAG with 2^80 references"

def refsJson (counts : Counts) : Json :=
  Json.mkObj (counts.toList.map fun (n, k) => (n.toString, toJson k))

def progress (message : String) : IO Unit := do
  if let some path ← IO.getEnv "MAAM_PROGRESS_FILE" then
    IO.FS.writeFile path message

def matchesPrefix (text modulePrefix : String) : Bool :=
  text == modulePrefix || text.startsWith (modulePrefix ++ ".")

def kindOf (info : ConstantInfo) : String :=
  match info with
  | .thmInfo _ => "theorem"
  | .axiomInfo _ => "axiom"
  | _ => "definition"

def isSorryName (name : Name) : Bool :=
  let s := name.toString
  s == "sorryAx" || s == "Lean.sorryAx"

structure ParseFailure where
  startByte : Nat
  endByte : Nat
  message : String
  deriving Inhabited

structure Source where
  map : FileMap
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
    if kind.toString.endsWith ".docComment" || kind.toString.endsWith ".moduleDoc"
        || (omitModifiers && kind.toString.endsWith ".declModifiers") then #[]
    else args.foldl (fun acc s => acc ++ leaves s omitModifiers) #[]
  | _ => #[]

def uniqueStarts (starts : Array Nat) : Array Nat := Id.run do
  let mut result : Array Nat := #[]
  for pos in starts.qsort (· < ·) do
    if result.back? != some pos then result := result.push pos
  return result

def hasLocalModifier (cmd : Syntax) : Bool :=
  if h : 2 < cmd.getArgs.size then
    let attrKind := cmd.getArgs[2]
    attrKind.getKind == `Lean.Parser.Term.attrKind &&
      attrKind.getArgs.any fun arg =>
        arg.getKind == `Lean.Parser.Term.local ||
        arg.getArgs.any (·.getKind == `Lean.Parser.Term.local)
  else
    false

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

-- Replay only parser context: proofs and definitions are never re-elaborated.
def parseSource (env : Environment) (fileName source : String) : IO Source := do
  let inputCtx := Parser.mkInputContext source fileName
  let (_, initial, headerMessages) ← Parser.parseHeader inputCtx
  let action : Lean.Elab.Frontend.FrontendM Source := do
    let mut starts : Array Nat := #[]
    let mut coreStarts : Array Nat := #[]
    let mut failures : Array ParseFailure := #[]
    let mut contextError := if headerMessages.hasErrors then some "module header parse failed" else none
    repeat
      Lean.Elab.Frontend.updateCmdPos
      let state ← Lean.Elab.Frontend.getCommandState
      let oldState ← Lean.Elab.Frontend.getParserState
      let scope := state.scopes.head!
      let (cmd, next, messages) := Parser.parseCommand inputCtx
        { env := state.env, options := scope.opts, currNamespace := scope.currNamespace, openDecls := scope.openDecls } oldState {}
      Lean.Elab.Frontend.setParserState next
      Lean.Elab.Frontend.setMessages {}
      let kind := cmd.getKind.toString
      let text := trimLeftSpaces (sliceBytes source (cmd.getPos?.getD oldState.pos).byteIdx (cmd.getTailPos?.getD next.pos).byteIdx)
      let commandStarts := uniqueStarts (leaves cmd)
      let commandStart := commandStarts[0]?.getD oldState.pos.byteIdx
      let commandFailed := next.recovering || messages.toList.any (fun msg =>
        msg.severity == .error && (inputCtx.fileMap.ofPosition msg.pos).byteIdx >= commandStart)
      if messages.hasErrors then
        failures := failures.push
          { startByte := oldState.pos.byteIdx
            endByte := if commandFailed then next.pos.byteIdx else commandStart
            message := s!"command parse failed at line {(inputCtx.fileMap.toPosition oldState.pos).line}; kind={kind}" }
        if ["local ", "open ", "namespace ", "section", "noncomputable section", "end"].any (fun p => text.startsWith p) then
          contextError := some "a parser-context command failed to parse"
      if !commandFailed then
        starts := starts ++ commandStarts
        coreStarts := coreStarts ++ leaves cmd true
        let localSyntax := (kind.endsWith ".notation" || kind.endsWith ".mixfix" || kind.endsWith ".syntax") && hasLocalModifier cmd
        if ["Lean.Parser.Command.namespace", "Lean.Parser.Command.section",
            "Lean.Parser.Command.noncomputableSection", "Lean.Parser.Command.end",
            "Lean.Parser.Command.open", "Lean.Parser.Command.set_option"].contains kind || localSyntax then
          Lean.Elab.Frontend.elabCommandAtFrontend cmd
          if (← Lean.Elab.Frontend.getCommandState).messages.hasErrors then
            contextError := some s!"parser context replay failed: {kind}"
          Lean.Elab.Frontend.setMessages {}
      if Parser.isTerminalCommand cmd then break
      if next.pos <= oldState.pos then
        contextError := some "command parser made no progress"
        break
    return { map := inputCtx.fileMap, starts := uniqueStarts starts, coreStarts := uniqueStarts coreStarts, failures, contextError }
  let (result, _) ← (action.run { inputCtx }).run
    { commandState := Lean.Elab.Command.mkState env {} {}, parserState := initial, cmdPos := 0 }
  return result

def lowerBound (a : Array Nat) (value : Nat) : Nat := Id.run do
  let mut low := 0
  let mut high := a.size
  while low < high do
    let mid := (low + high) / 2
    if a[mid]! < value then low := mid + 1 else high := mid
  return low

def checkParser (env : Environment) : IO Unit := do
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
  IO.eprintln "Contextual source-parser checks passed"

def sourceData (env : Environment) (name : Name) (source : Source) : Json := Id.run do
  let range := declRangeExt.find? (level := .exported) env name <|>
    declRangeExt.find? (level := .server) env name
  let some range := range | return Json.mkObj [("status", toJson "no_declaration_range")]
  if let some err := source.contextError then
    return Json.mkObj [("status", toJson "source_context_error"), ("error", toJson err)]
  let startPos := source.map.ofPosition range.range.pos
  let stopPos := source.map.ofPosition range.range.endPos
  for failure in source.failures do
    if failure.startByte < stopPos.byteIdx && startPos.byteIdx < failure.endByte then
      return Json.mkObj [("status", toJson "source_parse_error"), ("error", toJson failure.message)]
  let selectedStart := source.map.ofPosition range.selectionRange.pos
  let selectedEnd := source.map.ofPosition range.selectionRange.endPos
  let selected := sliceBytes source.map.source selectedStart.byteIdx selectedEnd.byteIdx
  let userName := (privateToUserName name.eraseMacroScopes).toString
  let named := selected == userName || userName.endsWith ("." ++ selected)
  let count := lowerBound source.starts stopPos.byteIdx - lowerBound source.starts startPos.byteIdx
  return Json.mkObj [
    ("status", toJson (if named && !selected.isEmpty then "named_source" else "shared_or_generated_source")),
    ("tokens", toJson count),
    ("tokens_without_modifiers", toJson (lowerBound source.coreStarts stopPos.byteIdx - lowerBound source.coreStarts startPos.byteIdx)),
    ("selected_name", toJson selected),
    ("start_line", toJson range.range.pos.line), ("end_line", toJson range.range.endPos.line),
    ("start_byte", toJson startPos.byteIdx), ("end_byte", toJson stopPos.byteIdx)]

structure Config where
  moduleName : String := ""
  output : String := ""
  prefixes : List String := []
  targets : List String := []
  sourceRoot : Option String := none
  revision : Option String := none
  unsafeAsPrimitive : Bool := false
  selfCheck : Bool := false

def parseArgs : List String → Config → Except String Config
  | [], cfg => .ok cfg
  | "--module" :: value :: rest, cfg => parseArgs rest { cfg with moduleName := value }
  | "--output" :: value :: rest, cfg => parseArgs rest { cfg with output := value }
  | "--expand-prefix" :: value :: rest, cfg => parseArgs rest { cfg with prefixes := cfg.prefixes ++ [value] }
  | "--target" :: value :: rest, cfg => parseArgs rest { cfg with targets := cfg.targets ++ [value] }
  | "--source-root" :: value :: rest, cfg => parseArgs rest { cfg with sourceRoot := some value }
  | "--revision" :: value :: rest, cfg => parseArgs rest { cfg with revision := some value }
  | "--unsafe-as-primitive" :: rest, cfg => parseArgs rest { cfg with unsafeAsPrimitive := true }
  | "--self-check" :: rest, cfg => parseArgs rest { cfg with selfCheck := true }
  | _, _ =>
    .error "usage: Export.lean --module M --output FILE.jsonl [--expand-prefix P]... [--target DECL]... [--source-root DIR] [--revision REV] [--unsafe-as-primitive] [--self-check]"

def exportStream (env : Environment) (cfg : Config) : IO Unit := do
  let moduleNames := env.header.moduleNames.map Name.toString
  let scopedModules := moduleNames.map fun m => cfg.prefixes.any (matchesPrefix m)
  let isScoped := fun n => (env.getModuleIdxFor? n).any fun i => scopedModules[i.toNat]!
  let roots :=
    if cfg.targets.isEmpty then
      env.constants.toList.filterMap fun (n, _) => if isScoped n then some n else none
    else
      cfg.targets.map String.toName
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
    if cfg.unsafeAsPrimitive then
      "Sort, out-of-scope declarations and unsafe declarations are explicit primitive boundaries"
    else
      "Sort and out-of-scope declarations only; unsafe definitions retained"
  let tokenPolicy :=
    if cfg.sourceRoot.isSome then
      "distinct original syntax-leaf starts in declaration ranges; parser context replay; comments excluded; named/shared source and modifier sensitivity separate"
    else
      "source token parsing disabled (pass --source-root DIR to enable)"
  handle.putStrLn <| (Json.mkObj [
    ("record", toJson "metadata"),
    ("schema_version", toJson (1 : Nat)),
    ("corpus_id", toJson ("lean:" ++ cfg.moduleName)),
    ("length_basis", toJson "references"),
    ("module", toJson cfg.moduleName),
    ("scope", toJson scopeDescription),
    ("expand_module_prefixes", toJson cfg.prefixes),
    ("targets", toJson cfg.targets),
    ("revision", toJson cfg.revision),
    ("exporter_commit", toJson exporterCommit),
    ("lean_version", toJson Lean.versionString),
    ("import_policy", toJson "initializers enabled; imported environment persistent until process exit"),
    ("primitive_policy", toJson primitivePolicy),
    ("token_policy", toJson tokenPolicy),
    ("root_count", toJson roots.length)]).compress
  let mut queue := roots.toArray
  let mut seen : Std.HashSet Name := {}
  let mut sources : Std.HashMap String Source := {}
  let mut done := 0
  while !queue.isEmpty do
    let name := queue.back!
    queue := queue.pop
    if seen.contains name then continue
    seen := seen.insert name
    if name == sortName then
      handle.putStrLn <| (Json.mkObj [
        ("record", toJson "node"),
        ("name", toJson name.toString),
        ("kind", toJson "primitive"),
        ("module", toJson ""),
        ("unsafe", toJson false),
        ("admitted", toJson false),
        ("signature", Json.mkObj []),
        ("body", Json.null),
        ("source", Json.mkObj [("status", toJson "primitive")])]).compress
      continue
    let some info := env.find? name
      | throw <| IO.userError s!"unknown declaration: {name}"
    let moduleName := (env.getModuleIdxFor? name).map (fun i => moduleNames[i.toNat]!) |>.getD ""
    let inExpansion := isScoped name || rootSet.contains name
    let primitive := !inExpansion || (cfg.unsafeAsPrimitive && info.isUnsafe)
    let sig := if primitive then ({} : Counts) else collect info.type
    let body := if primitive then none else info.value? (allowOpaque := true) |>.map collect
    for (dep, _) in sig.toList do queue := queue.push dep
    if let some refs := body then
      for (dep, _) in refs.toList do queue := queue.push dep
    let mut source := Json.mkObj [("status", toJson (if primitive then "primitive" else "skipped"))]
    if !primitive then
      if let some sourceRoot := cfg.sourceRoot then
        if !(sources.contains moduleName) then
          let path := System.FilePath.mk sourceRoot / ((moduleName.replace "." "/") ++ ".lean")
          if ← path.pathExists then
            let text ← IO.FS.readFile path
            sources := sources.insert moduleName (← parseSource env path.toString text)
          else
            sources := sources.insert moduleName
              { map := FileMap.ofString "", starts := #[], coreStarts := #[], contextError := some "source_file_missing" }
        source := sourceData env name (sources[moduleName]!)
    let admitted := isSorryName name || (cfg.unsafeAsPrimitive && info.isUnsafe)
    handle.putStrLn <| (Json.mkObj [
      ("record", toJson "node"),
      ("name", toJson name.toString),
      ("kind", toJson (if primitive then "primitive" else kindOf info)),
      ("module", toJson moduleName),
      ("unsafe", toJson info.isUnsafe),
      ("admitted", toJson admitted),
      ("signature", refsJson sig),
      ("body", body.map refsJson |>.getD Json.null),
      ("source", source)]).compress
    done := done + 1
    if done % 1000 == 0 then progress s!"exporting; vertices={seen.size}; modules={sources.size}"
    if done % 25000 == 0 then IO.eprintln s!"Exported {done} declarations"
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
    MAAMExport.progress "environment loaded; checking occurrence counts and source parser"
    MAAMExport.checkCounts
    MAAMExport.checkParser env
  MAAMExport.exportStream env cfg
  return 0

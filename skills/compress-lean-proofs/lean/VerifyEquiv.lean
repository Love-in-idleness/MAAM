/- Standalone Challenge-Solution equivalence, stratified axiom, reachability,
   dead-declaration, and source-token auditor for the compress-lean-proofs skill.
   Zero dependency on MAAM; compatible with Lean 4.24+ and external Lake libraries. -/
import Lean

open Lean Meta
set_option maxRecDepth 10000

namespace CompressVerify

structure TargetSpec where
  name : String
  expectedConst : Option String := none
  expectedTypeKey : Option String := none
  expectedLevelParams : Option (List String) := none
  deriving FromJson

structure SourceSpec where
  moduleName : String
  path : String
  deriving FromJson

structure Config where
  entryModules : List String
  auditedModules : List String
  targets : List TargetSpec
  sources : Option (List SourceSpec) := none
  allowedModulePrefixes : Option (List String) := none
  allowedCoreAxioms : Option (List String) := none
  declaredAssumptionAxioms : Option (List String) := none
  declaredAssumptionPrefixes : Option (List String) := none
  deriving FromJson

def cfgSources (cfg : Config) : List SourceSpec :=
  cfg.sources.getD []

def cfgAllowedModulePrefixes (cfg : Config) : List String :=
  cfg.allowedModulePrefixes.getD []

def cfgAllowedCoreAxioms (cfg : Config) : List String :=
  cfg.allowedCoreAxioms.getD ["propext", "Classical.choice", "Quot.sound"]

def cfgDeclaredAssumptionAxioms (cfg : Config) : List String :=
  cfg.declaredAssumptionAxioms.getD []

def cfgDeclaredAssumptionPrefixes (cfg : Config) : List String :=
  cfg.declaredAssumptionPrefixes.getD []

def moduleOf (env : Environment) (name : Name) : String :=
  match env.getModuleIdxFor? name with
  | none => ""
  | some i => env.header.moduleNames[i.toNat]!.toString

def prefixMatches (name scopePrefix : String) : Bool :=
  name == scopePrefix || name.startsWith (scopePrefix ++ ".")

def matchesAnyPrefix (name : String) (prefixes : List String) : Bool :=
  prefixes.any (prefixMatches name)

partial def normalizeExpr : Expr → Expr
  | .lam _ t b _ => .lam .anonymous (normalizeExpr t) (normalizeExpr b) .default
  | .forallE _ t b _ => .forallE .anonymous (normalizeExpr t) (normalizeExpr b) .default
  | .letE _ t v b _ => .letE .anonymous (normalizeExpr t) (normalizeExpr v) (normalizeExpr b) false
  | .mdata _ b => normalizeExpr b
  | .proj n i b => .proj n i (normalizeExpr b)
  | .app f x => .app (normalizeExpr f) (normalizeExpr x)
  | other => other

def typeKey (e : Expr) : String :=
  (repr (normalizeExpr e)).pretty

def exprStats (root : Expr) : Except String (Nat × List Name) := do
  let mut seen : Std.HashSet ExprStructEq := {}
  let mut pending := #[root]
  let mut uniqueNodes := 0
  let mut names : Std.HashSet Name := {}
  while !pending.isEmpty do
    let e := pending.back!
    pending := pending.pop
    if seen.contains ⟨e⟩ then continue
    seen := seen.insert ⟨e⟩
    match e with
    | .mdata _ value => pending := pending.push value
    | _ =>
      uniqueNodes := uniqueNodes + 1
      match e with
      | .const name _ => names := names.insert name
      | .app f x => pending := pending.push f |>.push x
      | .lam _ type body _ | .forallE _ type body _ =>
        pending := pending.push type |>.push body
      | .letE _ type value body _ =>
        pending := pending.push type |>.push value |>.push body
      | .proj _ _ value => pending := pending.push value
      | _ => pure ()
  return (uniqueNodes, names.toList)

def kindOf (info : ConstantInfo) : String :=
  match info with
  | .thmInfo _ => "theorem"
  | .axiomInfo _ => "axiom"
  | .defnInfo _ => "definition"
  | .inductInfo _ => "inductive"
  | .ctorInfo _ => "constructor"
  | .recInfo _ => "recursor"
  | .opaqueInfo _ => "opaque"
  | .quotInfo _ => "quot"

partial def leaves : Syntax → Array Nat
  | .missing => #[]
  | .atom (.original _ pos _ _) _ => #[pos.byteIdx]
  | .ident (.original _ pos _ _) _ _ _ => #[pos.byteIdx]
  | .node _ kind args =>
    if kind.toString.endsWith ".docComment" || kind.toString.endsWith ".moduleDoc" then #[]
    else args.foldl (fun a s => a ++ leaves s) #[]
  | _ => #[]

def uniquePositions (a : Array Nat) : Array Nat := Id.run do
  let mut result := #[]
  for p in a.qsort (· < ·) do
    if result.back? != some p then result := result.push p
  return result

def countSourceTokens (env : Environment) (path text : String) : IO Nat := do
  let inputCtx := Parser.mkInputContext text path
  let (header, initial, messages) ← Parser.parseHeader inputCtx
  if messages.hasErrors then
    throw <| IO.userError s!"source header failed to parse: {path}"
  let action : Lean.Elab.Frontend.FrontendM (Array Syntax) := do
    let mut commands := #[]
    repeat
      Lean.Elab.Frontend.updateCmdPos
      let state ← Lean.Elab.Frontend.getCommandState
      let old ← Lean.Elab.Frontend.getParserState
      let scope := state.scopes.head!
      let (cmd, next, msgs) := Parser.parseCommand inputCtx
        { env := state.env, options := scope.opts, currNamespace := scope.currNamespace,
          openDecls := scope.openDecls } old {}
      if msgs.hasErrors || next.recovering then
        throw <| IO.userError s!"source command failed to parse: {path}"
      Lean.Elab.Frontend.setParserState next
      Lean.Elab.Frontend.setMessages {}
      commands := commands.push cmd
      let kind := cmd.getKind.toString
      if ["Lean.Parser.Command.namespace", "Lean.Parser.Command.section",
          "Lean.Parser.Command.noncomputableSection", "Lean.Parser.Command.end",
          "Lean.Parser.Command.open", "Lean.Parser.Command.set_option"].contains kind then
        Lean.Elab.Frontend.elabCommandAtFrontend cmd
        Lean.Elab.Frontend.setMessages {}
      if Parser.isTerminalCommand cmd then break
      if next.pos <= old.pos then
        throw <| IO.userError s!"source parser made no progress: {path}"
    return commands
  let (commands, _) ← (action.run { inputCtx }).run
    { commandState := Lean.Elab.Command.mkState env {} {}, parserState := initial, cmdPos := 0 }
  let starts := uniquePositions <| commands.foldl (fun a cmd => a ++ leaves cmd) (leaves header)
  return starts.size

def isDeclaredAssumption (cfg : Config) (axName modName : String) : Bool :=
  (cfgDeclaredAssumptionAxioms cfg).contains axName ||
  matchesAnyPrefix axName (cfgDeclaredAssumptionPrefixes cfg) ||
  matchesAnyPrefix modName (cfgDeclaredAssumptionPrefixes cfg)

def reachableFrom (env : Environment) (roots : List Name) : IO (Std.HashSet Name) := do
  let mut queue : Array Name := roots.toArray
  let mut seen : Std.HashSet Name := {}
  while !queue.isEmpty do
    let name := queue.back!
    queue := queue.pop
    if seen.contains name then continue
    seen := seen.insert name
    let some info := env.find? name | continue
    let (_, sigRefs) ← IO.ofExcept (exprStats info.type)
    queue := queue ++ sigRefs.toArray
    if let some value := info.value? (allowOpaque := true) then
      let (_, valRefs) ← IO.ofExcept (exprStats value)
      queue := queue ++ valRefs.toArray
  return seen

def isUserDecl (name : Name) : Bool :=
  if !name.isInternal then true
  else if isPrivateName name then !(privateToUserName name).isInternal
  else false

def audit (env : Environment) (cfg : Config) : IO Json := do
  let importedModules := env.header.moduleNames.toList.map Name.toString
  let allowedModPrefixes := cfgAllowedModulePrefixes cfg
  if !allowedModPrefixes.isEmpty then
    for mod in importedModules do
      if !(matchesAnyPrefix mod allowedModPrefixes) then
        throw <| IO.userError s!"forbidden imported module: {mod}"
  for mod in cfg.auditedModules do
    if !(importedModules.contains mod) then
      throw <| IO.userError s!"audited module not imported by entry: {mod}"

  -- Audit each target theorem and record its reachable dependency set.
  let mut targetRows : Array Json := #[]
  let mut perTargetReach : List (String × Std.HashSet Name) := []
  let mut allTargetRoots : List Name := []
  let mut allGoalsPreserved : Bool := true

  for target in cfg.targets do
    let tName := target.name.toName
    let some info := env.find? tName
      | throw <| IO.userError s!"unknown target declaration: {target.name}"
    let k := kindOf info
    let lvls := info.levelParams.map Name.toString
    let tKey := typeKey info.type
    let ppAction : MetaM String := do
      return (← ppExpr info.type).pretty
    let (tPretty, _, _) ← ppAction.toIO { fileName := "<verify>", fileMap := default } { env }

    let mut preserved := (k == "theorem")
    let mut failureReasons : List String := []
    if k != "theorem" then
      failureReasons := failureReasons ++ [s!"expected theorem, got {k}"]

    if let some expConst := target.expectedConst then
      let some expInfo := env.find? expConst.toName
        | throw <| IO.userError s!"unknown expected constant: {expConst}"
      if !expInfo.levelParams.isEmpty then
        preserved := false
        failureReasons := failureReasons ++ ["expected constant must be monomorphic"]
      else
        let checkDefEq : MetaM Bool := do
          if !(← Meta.isProp (mkConst expConst.toName)) then return false
          Meta.isDefEq info.type (mkConst expConst.toName)
        let (same, _, _) ← checkDefEq.toIO { fileName := "<verify-goal>", fileMap := default } { env }
        if !same then
          preserved := false
          failureReasons := failureReasons ++ [s!"type is not definitionally equal to {expConst}"]

    if let some expKey := target.expectedTypeKey then
      if tKey != expKey then
        preserved := false
        failureReasons := failureReasons ++ ["normalized target type signature changed"]

    if let some expLvls := target.expectedLevelParams then
      if lvls != expLvls then
        preserved := false
        failureReasons := failureReasons ++ ["target universe level parameters changed"]

    if !preserved then
      allGoalsPreserved := false

    let (sigNodes, _) ← IO.ofExcept (exprStats info.type)
    let (bodyNodes, directRefs) ← match info.value? (allowOpaque := true) with
      | some v => IO.ofExcept (exprStats v)
      | none =>
        allGoalsPreserved := false
        failureReasons := failureReasons ++ ["target has no proof value"]
        pure (0, [])

    let reach ← reachableFrom env [tName]
    perTargetReach := perTargetReach ++ [(target.name, reach)]
    allTargetRoots := allTargetRoots ++ [tName]
    let reachedAudited := (reach.toList.filter fun n =>
      isUserDecl n && cfg.auditedModules.contains (moduleOf env n)).map Name.toString
      |>.mergeSort (· < ·)

    targetRows := targetRows.push <| Json.mkObj [
      ("name", toJson target.name),
      ("module", toJson (moduleOf env tName)),
      ("kind", toJson k),
      ("level_params", toJson lvls),
      ("type_key", toJson tKey),
      ("type_pretty", toJson tPretty),
      ("expected_const", toJson target.expectedConst),
      ("goal_preserved", toJson preserved),
      ("failure_reasons", toJson failureReasons),
      ("signature_expr_nodes", toJson sigNodes),
      ("proof_expr_nodes", toJson bodyNodes),
      ("direct_proof_dependencies", toJson (directRefs.map Name.toString |>.mergeSort (· < ·))),
      ("reachable_audited_declarations", toJson reachedAudited)]

  -- Audit axioms and unsafe dependencies across auditedModules and all target closures.
  let mut auditRoots : List Name := allTargetRoots
  for (name, _) in env.constants.toList do
    if cfg.auditedModules.contains (moduleOf env name) then
      auditRoots := name :: auditRoots
  let fullClosure ← reachableFrom env auditRoots

  let mut coreAxioms : Std.HashSet String := {}
  let mut declaredAssumptions : Std.HashSet String := {}
  let mut untrackedOrSorry : Std.HashSet String := {}
  let mut unsafeDeps : Std.HashSet String := {}
  for name in fullClosure.toList do
    let some info := env.find? name | continue
    let mod := moduleOf env name
    if info.isUnsafe then
      unsafeDeps := unsafeDeps.insert name.toString
    match info with
    | .axiomInfo _ =>
      let axStr := name.toString
      if axStr == "sorryAx" || axStr == "Lean.sorryAx" then
        untrackedOrSorry := untrackedOrSorry.insert axStr
      else if (cfgAllowedCoreAxioms cfg).contains axStr then
        coreAxioms := coreAxioms.insert axStr
      else if isDeclaredAssumption cfg axStr mod then
        declaredAssumptions := declaredAssumptions.insert axStr
      else
        untrackedOrSorry := untrackedOrSorry.insert axStr
    | _ => pure ()

  -- Inventory declarations in auditedModules (including reachability, dead status, and line ranges).
  let mut declRows : Array Json := #[]
  let mut moduleNodes : Std.HashMap String Nat := {}
  for mod in cfg.auditedModules do
    moduleNodes := moduleNodes.insert mod 0

  let mut auditedConstants : List (Name × ConstantInfo) := []
  for (name, info) in env.constants.toList do
    let mod := moduleOf env name
    if cfg.auditedModules.contains mod && isUserDecl name then
      auditedConstants := (name, info) :: auditedConstants
  let sortedConstants := auditedConstants.mergeSort (fun a b => a.1.toString < b.1.toString)

  for (name, info) in sortedConstants do
    let mod := moduleOf env name
    let (sigNodes, sigRefs) ← IO.ofExcept (exprStats info.type)
    let (valNodes, valRefs) ← match info.value? (allowOpaque := true) with
      | some v => IO.ofExcept (exprStats v)
      | none => pure (0, [])
    let prev := moduleNodes.getD mod 0
    moduleNodes := moduleNodes.insert mod (prev + sigNodes + valNodes)
    let reachedBy := (perTargetReach.filter fun (_, r) => r.contains name).map (·.1)
    let rangeOpt := declRangeExt.find? (level := .exported) env name <|>
      declRangeExt.find? (level := .server) env name
    let (startLine, endLine) := match rangeOpt with
      | some r => (some r.range.pos.line, some r.range.endPos.line)
      | none => (none, none)
    let mut directSet : Std.HashSet String := {}
    for dep in sigRefs ++ valRefs do
      directSet := directSet.insert dep.toString
    declRows := declRows.push <| Json.mkObj [
      ("name", toJson name.toString),
      ("module", toJson mod),
      ("kind", toJson (kindOf info)),
      ("expr_nodes", toJson (sigNodes + valNodes)),
      ("direct_dependencies", toJson (directSet.toList.mergeSort (· < ·))),
      ("reachable_from_targets", toJson reachedBy),
      ("is_dead", toJson reachedBy.isEmpty),
      ("start_line", toJson startLine),
      ("end_line", toJson endLine)]

  -- Measure source tokens & UTF-8 bytes for each supplied source file.
  let mut sourceRows : Array Json := #[]
  for src in cfgSources cfg do
    let text ← IO.FS.readFile src.path
    let tokens ← countSourceTokens env src.path text
    sourceRows := sourceRows.push <| Json.mkObj [
      ("module", toJson src.moduleName),
      ("source_tokens", toJson tokens),
      ("source_utf8_bytes", toJson text.utf8ByteSize),
      ("expr_nodes", toJson (moduleNodes.getD src.moduleName 0))]

  let cleanAxioms := untrackedOrSorry.isEmpty && unsafeDeps.isEmpty
  return Json.mkObj [
    ("lean_version", toJson Lean.versionString),
    ("entry_modules", toJson cfg.entryModules),
    ("imported_modules", toJson (importedModules.mergeSort (· < ·))),
    ("audited_closure_declarations", toJson fullClosure.size),
    ("all_goals_preserved", toJson allGoalsPreserved),
    ("axioms", Json.mkObj [
      ("core_axioms", toJson (coreAxioms.toList.mergeSort (· < ·))),
      ("declared_assumption_axioms", toJson (declaredAssumptions.toList.mergeSort (· < ·))),
      ("untracked_or_sorry_axioms", toJson (untrackedOrSorry.toList.mergeSort (· < ·))),
      ("unsafe_dependencies", toJson (unsafeDeps.toList.mergeSort (· < ·))),
      ("clean_kernel_axioms", toJson cleanAxioms),
      ("unconditional_core_only", toJson (cleanAxioms && declaredAssumptions.isEmpty))]),
    ("targets", Json.arr targetRows),
    ("sources", Json.arr sourceRows),
    ("declarations", Json.arr declRows),
    ("verification", toJson "compress_lean_proofs_kernel_equivalence_audit")]

end CompressVerify

unsafe def main (args : List String) : IO UInt32 := do
  let [input, output] := args
    | throw <| IO.userError "usage: VerifyEquiv.lean INPUT_JSON OUTPUT_JSON"
  let config ← IO.ofExcept <| Json.parse (← IO.FS.readFile input)
  let cfg : CompressVerify.Config ← IO.ofExcept (fromJson? config)
  if cfg.entryModules.isEmpty then
    throw <| IO.userError "entryModules must be nonempty"
  initSearchPath (← findSysroot)
  enableInitializersExecution
  let imports := cfg.entryModules.toArray.map (fun m => { module := m.toName : Import })
  let env ← importModules imports {} (leakEnv := true) (loadExts := true)
  let result ← CompressVerify.audit env cfg
  IO.FS.writeFile output result.pretty
  return 0

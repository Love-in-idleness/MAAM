/- Unified Lean 4 kernel auditor for MAAM.
   Uses linear-time DAG-deduplicated Expr node counting (Std.HashSet ExprStructEq)
   and 3-tier stratified axiom classification across all modes:
   - Controlled isolated package/migration audits (allowedModules, targets, sources, strictAxioms)
   - Charged-module declaration inventories including compiler auxiliaries (inventoryModules)
   - External multi-repo Lake cross-paper dependency & axiom audits (paperPrefixes, packagePrefixes) -/
import Lean

open Lean
set_option maxRecDepth 10000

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
      | .error _ => throw "config requires nonempty moduleNames or moduleName"
  let allowedModules ← getStrList obj "allowedModules" []
  let auditedModules ← getStrList obj "auditedModules" []
  let paperPrefixes ← getStrList obj "paperPrefixes" []
  let packagePrefixes ← getStrList obj "packagePrefixes" []
  let packageModules ← getStrList obj "packageModules" []
  let requiredDeclarations ← getStrList obj "requiredDeclarations" []
  let defaultCore := ["propext", "Classical.choice", "Quot.sound"]
  let allowedCoreAxioms ←
    match obj.getObjVal? "allowedCoreAxioms" with
    | .ok val =>
      match val with
      | .null => pure defaultCore
      | _ => fromJson? val
    | .error _ =>
      match obj.getObjVal? "allowedAxioms" with
      | .ok val =>
        match val with
        | .null => pure defaultCore
        | _ => fromJson? val
      | .error _ => pure defaultCore
  let declaredAssumptionAxioms ← getStrList obj "declaredAssumptionAxioms" []
  let declaredAssumptionPrefixes ← getStrList obj "declaredAssumptionPrefixes" []
  let strictAxioms ← getBoolField obj "strictAxioms" false
  let targets ← parseTargets obj
  let sources ← parseSources obj
  let invMods ← getStrList obj "inventoryModules" []
  let chargedLegacy ← getStrList obj "chargedModules" []
  let inventoryModules := if !invMods.isEmpty then invMods else chargedLegacy
  return {
    moduleNames, allowedModules, auditedModules, paperPrefixes, packagePrefixes,
    packageModules, requiredDeclarations, allowedCoreAxioms,
    declaredAssumptionAxioms, declaredAssumptionPrefixes,
    strictAxioms, targets, sources, inventoryModules
  }

def moduleOf (env : Environment) (name : Name) : String :=
  match env.getModuleIdxFor? name with
  | none => ""
  | some i => env.header.moduleNames[i.toNat]!.toString

def prefixMatches (name scopePrefix : String) : Bool :=
  name == scopePrefix || name.startsWith (scopePrefix ++ ".")

def matchesAnyPrefix (name : String) (prefixes : List String) : Bool :=
  prefixes.any (prefixMatches name)

def isSorryName (axStr : String) : Bool :=
  axStr == "sorryAx" || axStr == "Lean.sorryAx"

/-- Distinguish user-authored declarations (including `private theorem`/`private def`)
    from compiler-generated auxiliaries such as `_cstage1` or `_closed_0`. -/
def isUserDecl (name : Name) : Bool :=
  if isPrivateName name then
    !(privateToUserName name).isInternal
  else
    !name.isInternal

def displayDeclName (name : Name) : String :=
  if isPrivateName name then
    (privateToUserName name).toString
  else
    name.toString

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

/-- Linear-time DAG-deduplicated Expr node count & direct constant references.
    Metadata wrappers are traversed transparently without inflating node counts. -/
def exprStats (root : Expr) : Nat × List Name := Id.run do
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

-- Optional source parsing for controlled package/migration source-token accounting.
partial def leaves : Syntax → Array Nat
  | .missing => #[]
  | .atom (.original _ pos _ _) _ => #[pos.byteIdx]
  | .ident (.original _ pos _ _) _ _ _ => #[pos.byteIdx]
  | .node _ kind args =>
    if kind.toString.endsWith ".docComment" || kind.toString.endsWith ".moduleDoc" then #[]
    else args.foldl (fun a s => a ++ leaves s) #[]
  | _ => #[]

def unique (a : Array Nat) : Array Nat := Id.run do
  let mut result := #[]
  for p in a.qsort (· < ·) do
    if result.back? != some p then result := result.push p
  return result

partial def findSimpleValue (stx : Syntax) : Option Syntax :=
  if stx.getKind.toString == "Lean.Parser.Command.declValSimple" then some stx
  else stx.getArgs.findSome? findSimpleValue

partial def findDeclarationAt (selected : Nat) (stx : Syntax) : Option Syntax :=
  if stx.getKind.toString == "Lean.Parser.Command.declaration" then
    let pos := unique (leaves stx)
    if !pos.isEmpty && pos[0]! <= selected && selected <= pos.back! then some stx else none
  else
    stx.getArgs.findSome? (findDeclarationAt selected)

def hasLocalModifier (cmd : Syntax) : Bool :=
  if h : 2 < cmd.getArgs.size then
    let attrKind := cmd.getArgs[2]
    attrKind.getKind == `Lean.Parser.Term.attrKind &&
      attrKind.getArgs.any fun arg =>
        arg.getKind == `Lean.Parser.Term.local ||
        arg.getArgs.any (·.getKind == `Lean.Parser.Term.local)
  else
    false

structure ParsedSource where
  map : FileMap
  commands : Array Syntax
  starts : Array Nat

def parseSource (env : Environment) (path source : String) : IO ParsedSource := do
  let inputCtx := Parser.mkInputContext source path
  let (header, initial, messages) ← Parser.parseHeader inputCtx
  if messages.hasErrors then throw <| IO.userError s!"source header failed: {path}"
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
        throw <| IO.userError "source command failed to parse"
      Lean.Elab.Frontend.setParserState next
      Lean.Elab.Frontend.setMessages {}
      commands := commands.push cmd
      let kind := cmd.getKind.toString
      let localSyntax := (kind.endsWith ".notation" || kind.endsWith ".mixfix" || kind.endsWith ".syntax") && hasLocalModifier cmd
      if ["Lean.Parser.Command.namespace", "Lean.Parser.Command.section",
          "Lean.Parser.Command.noncomputableSection", "Lean.Parser.Command.end",
          "Lean.Parser.Command.open", "Lean.Parser.Command.set_option"].contains kind || localSyntax then
        Lean.Elab.Frontend.elabCommandAtFrontend cmd
        if (← Lean.Elab.Frontend.getCommandState).messages.hasErrors then
          throw <| IO.userError "source context replay failed"
        Lean.Elab.Frontend.setMessages {}
      if Parser.isTerminalCommand cmd then break
      if next.pos <= old.pos then throw <| IO.userError "source parser made no progress"
    return commands
  let (commands, _) ← (action.run { inputCtx }).run
    { commandState := Lean.Elab.Command.mkState env {} {}, parserState := initial, cmdPos := 0 }
  let starts := unique <| commands.foldl (fun a cmd => a ++ leaves cmd) (leaves header)
  return { map := inputCtx.fileMap, commands, starts }

def sourceSplit (env : Environment) (name : Name) (source : ParsedSource) : IO Json := do
  let range := declRangeExt.find? (level := .exported) env name <|>
    declRangeExt.find? (level := .server) env name
  let some range := range | throw <| IO.userError s!"no source range for {name}"
  let selected := (source.map.ofPosition range.selectionRange.pos).byteIdx
  for cmd in source.commands do
    let positions := unique (leaves cmd)
    if positions.isEmpty then continue
    if positions[0]! <= selected && selected <= positions.back! then
      let targetStx ←
        match findDeclarationAt selected cmd with
        | some decl => pure decl
        | none =>
          if cmd.getKind.toString == "Lean.Parser.Command.mutual" then
            throw <| IO.userError s!"mutual declaration not found: {name}"
          else
            pure cmd
      let targetPositions := unique (leaves targetStx)
      let some value := findSimpleValue targetStx
        | throw <| IO.userError s!"source split supports only := declarations: {name}"
      let some delimiter := value[0].getPos?
        | throw <| IO.userError s!"missing := position: {name}"
      let signature := targetPositions.filter (· < delimiter.byteIdx)
      let body := targetPositions.filter (· > delimiter.byteIdx)
      if signature.size + body.size + 1 != targetPositions.size then
        throw <| IO.userError s!"source token partition failed: {name}"
      return Json.mkObj [
        ("status", toJson "parsed_simple_declaration"),
        ("signature_tokens", toJson signature.size),
        ("body_tokens", toJson body.size),
        ("declaration_tokens", toJson targetPositions.size),
        ("separator_tokens", toJson (1 : Nat))]
  throw <| IO.userError s!"source command not found: {name}"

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

  -- 2. Seed transitive dependency closure & optional paper-prefix declaration analysis.
  let mut queue : Array Name := #[]
  let mut paperDecls : Array Json := #[]
  let mut paperDeclCount : Nat := 0
  let mut paperTheoremCount : Nat := 0
  let mut paperExprNodes : Nat := 0
  let mut directPackageDecls : Std.HashSet Name := {}
  let mut directPackageModules : Std.HashSet String := {}

  for (name, info) in env.constants.toList do
    let mod := moduleOf env name
    if cfg.auditedModules.contains mod then
      queue := queue.push name
    if !cfg.paperPrefixes.isEmpty && matchesAnyPrefix mod cfg.paperPrefixes then
      if isUserDecl name then
        queue := queue.push name
        let (sigNodes, sigRefs) := exprStats info.type
        let (valNodes, valRefs) := match info.value? (allowOpaque := true) with
          | some v => exprStats v
          | none => (0, [])
        let mut pkgRefs : Std.HashSet Name := {}
        for ref in sigRefs ++ valRefs do
          let refMod := moduleOf env ref
          if matchesAnyPrefix refMod cfg.packagePrefixes then
            pkgRefs := pkgRefs.insert ref
            directPackageDecls := directPackageDecls.insert ref
            directPackageModules := directPackageModules.insert refMod
        paperDeclCount := paperDeclCount + 1
        if kindOf info == "theorem" then paperTheoremCount := paperTheoremCount + 1
        paperExprNodes := paperExprNodes + sigNodes + valNodes
        paperDecls := paperDecls.push <| Json.mkObj [
          ("name", toJson (displayDeclName name)),
          ("module", toJson mod),
          ("kind", toJson (kindOf info)),
          ("signature_expr_nodes", toJson sigNodes),
          ("value_expr_nodes", toJson valNodes),
          ("direct_package_dependencies", toJson (pkgRefs.toList.map displayDeclName |>.mergeSort (· < ·)))]

  for target in cfg.targets do
    queue := queue.push target.name.toName |>.push target.expected.toName

  -- 3. Transitive closure walk with stratified 3-tier axiom classification.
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
        transitivePackageDecls := transitivePackageDecls.insert (displayDeclName name)
    if info.isUnsafe then
      if cfg.strictAxioms then
        throw <| IO.userError s!"unsafe dependency: {name}"
      unsafeDeps := unsafeDeps.insert name.toString
    match info with
    | .axiomInfo _ =>
      let axStr := name.toString
      if isSorryName axStr then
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
    let (_, sigRefs) := exprStats info.type
    queue := queue ++ sigRefs.toArray
    if let some value := info.value? (allowOpaque := true) then
      let (_, valRefs) := exprStats value
      queue := queue ++ valRefs.toArray

  -- 4. Optional source-file token parsing.
  let mut parsed : Std.HashMap String ParsedSource := {}
  let mut files : Array Json := #[]
  for source in cfg.sources do
    let text ← IO.FS.readFile source.path
    let data ← parseSource env source.path text
    parsed := parsed.insert source.moduleName data
    files := files.push <| Json.mkObj [
      ("module", toJson source.moduleName),
      ("source_tokens", toJson data.starts.size),
      ("source_utf8_bytes", toJson text.utf8ByteSize)]

  -- 5. Optional target theorem equivalence & proof-size audit.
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
    let (signatureSize, _) := exprStats info.type
    let some value := info.value? (allowOpaque := true)
      | throw <| IO.userError s!"theorem has no proof: {target.name}"
    let (bodySize, directRefs) := exprStats value
    let mod := moduleOf env target.name.toName
    let sourceJson ←
      if cfg.sources.isEmpty then
        pure Json.null
      else
        match parsed.get? mod with
        | some source => sourceSplit env target.name.toName source
        | none => throw <| IO.userError s!"missing target source: {mod}"
    targetsJson := targetsJson.push <| Json.mkObj [
      ("name", toJson target.name),
      ("expected", toJson target.expected),
      ("goal_preserved", toJson true),
      ("signature_expr_nodes", toJson signatureSize),
      ("proof_expr_nodes", toJson bodySize),
      ("direct_proof_dependencies", toJson (directRefs.map Name.toString |>.mergeSort (· < ·))),
      ("source", sourceJson)]

  -- 6. Optional full charged-module inventory (including compiler auxiliaries).
  let mut inventoryJson : Array Json := #[]
  for mod in cfg.inventoryModules do
    if !(importedModules.contains mod) then
      throw <| IO.userError s!"charged module not imported: {mod}"
    let entries := env.constants.toList.filter (fun entry => moduleOf env entry.1 == mod)
      |>.mergeSort (fun a b => a.1.toString < b.1.toString)
    if entries.isEmpty then
      throw <| IO.userError s!"charged module has no declarations: {mod}"
    let mut declarations : Array Json := #[]
    let mut total := 0
    for (name, info) in entries do
      if info.isUnsafe then
        throw <| IO.userError s!"unsafe inventory declaration: {name}"
      if kindOf info == "axiom" then
        throw <| IO.userError s!"axiom in charged inventory: {name}"
      let (sigNodes, sigRefs) := exprStats info.type
      let (valNodes, valRefs) := match info.value? (allowOpaque := true) with
        | some expression => exprStats expression
        | none => (0, [])
      total := total + sigNodes + valNodes
      let depSet : Std.HashSet Name := (sigRefs ++ valRefs).foldl (fun acc dep => acc.insert dep) {}
      declarations := declarations.push <| Json.mkObj [
        ("name", toJson name.toString),
        ("kind", toJson (kindOf info)),
        ("signature_expr_nodes", toJson sigNodes),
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
    ("schema_version", toJson (1 : Nat)),
    ("lean_version", toJson Lean.versionString),
    ("module", toJson primaryModule),
    ("entry_modules", toJson cfg.moduleNames),
    ("imported_modules", toJson (importedModules.mergeSort (· < ·))),
    ("expr_node_convention", toJson "dag_unique_nodes"),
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
    ("direct_package_modules", toJson (directPackageModules.toList.mergeSort (· < ·))),
    ("direct_package_declarations", toJson (directPackageDecls.toList.map displayDeclName |>.mergeSort (· < ·))),
    ("transitive_package_modules", toJson (transitivePackageModules.toList.mergeSort (· < ·))),
    ("transitive_package_declarations", toJson (transitivePackageDecls.toList.mergeSort (· < ·))),
    ("declarations", Json.arr paperDecls),
    ("verification", toJson "lean_kernel_dag_audit")]

end MAAMKernelAudit

unsafe def main (args : List String) : IO UInt32 := do
  let [input, output] := args
    | throw <| IO.userError "usage: KernelAudit.lean INPUT_JSON OUTPUT_JSON"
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

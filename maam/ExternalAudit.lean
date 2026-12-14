/- Generic Lean 4 kernel dependency and stratified axiom auditor for external Lake repositories.
   Distinguishes core axioms, explicitly declared assumption/megatheorem axioms,
   and untracked or sorryAx axioms without hardcoding Mathlib or Init-only imports. -/
import Lean

open Lean
set_option maxRecDepth 10000

namespace MAAMExternalAudit

structure Config where
  moduleNames : List String
  packagePrefixes : List String
  paperPrefixes : List String
  allowedCoreAxioms : List String := ["propext", "Classical.choice", "Quot.sound"]
  declaredAssumptionAxioms : List String := []
  declaredAssumptionPrefixes : List String := []
  deriving FromJson

def moduleOf (env : Environment) (name : Name) : String :=
  match env.getModuleIdxFor? name with
  | none => ""
  | some i => env.header.moduleNames[i.toNat]!.toString

def prefixMatches (name scopePrefix : String) : Bool :=
  name == scopePrefix || name.startsWith (scopePrefix ++ ".")

def matchesAnyPrefix (name : String) (prefixes : List String) : Bool :=
  prefixes.any (prefixMatches name)

def exprStats (root : Expr) : Except String (Nat × List Name) := do
  -- Deduplicate shared Expr DAG subterms by structural equality so large Mathlib/PaperLib
  -- proof terms audit in linear time without exponential tree-traversal blowup.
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

def isDeclaredAssumption (cfg : Config) (axName modName : String) : Bool :=
  cfg.declaredAssumptionAxioms.contains axName ||
  matchesAnyPrefix axName cfg.declaredAssumptionPrefixes ||
  matchesAnyPrefix modName cfg.declaredAssumptionPrefixes

def audit (env : Environment) (cfg : Config) : IO Json := do
  let importedModules := env.header.moduleNames.toList.map Name.toString
  let mut queue : Array Name := #[]
  let mut paperDecls : Array Json := #[]
  let mut paperDeclCount : Nat := 0
  let mut paperTheoremCount : Nat := 0
  let mut paperExprNodes : Nat := 0
  let mut directPackageDecls : Std.HashSet Name := {}
  let mut directPackageModules : Std.HashSet String := {}
  for (name, info) in env.constants.toList do
    let mod := moduleOf env name
    if matchesAnyPrefix mod cfg.paperPrefixes then
      if name.isInternal then continue
      queue := queue.push name
      let (sigNodes, sigRefs) ← IO.ofExcept (exprStats info.type)
      let (valNodes, valRefs) ← match info.value? (allowOpaque := true) with
        | some v => IO.ofExcept (exprStats v)
        | none => pure (0, [])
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
        ("name", toJson name.toString),
        ("module", toJson mod),
        ("kind", toJson (kindOf info)),
        ("signature_expr_nodes", toJson sigNodes),
        ("value_expr_nodes", toJson valNodes),
        ("direct_package_dependencies", toJson (pkgRefs.toList.map Name.toString |>.mergeSort (· < ·)))]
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
    let some info := env.find? name | continue
    let mod := moduleOf env name
    if matchesAnyPrefix mod cfg.packagePrefixes then
      transitivePackageModules := transitivePackageModules.insert mod
      if !name.isInternal then
        transitivePackageDecls := transitivePackageDecls.insert name.toString
    if info.isUnsafe then
      unsafeDeps := unsafeDeps.insert name.toString
    match info with
    | .axiomInfo _ =>
      let axStr := name.toString
      if axStr == "sorryAx" || axStr == "Lean.sorryAx" then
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
        untrackedOrSorry := untrackedOrSorry.insert axStr
    | _ => pure ()
    let (_, sigRefs) ← IO.ofExcept (exprStats info.type)
    queue := queue ++ sigRefs.toArray
    if let some value := info.value? (allowOpaque := true) then
      let (_, valRefs) ← IO.ofExcept (exprStats value)
      queue := queue ++ valRefs.toArray
  let cleanKernel := untrackedOrSorry.isEmpty && unsafeDeps.isEmpty
  return Json.mkObj [
    ("lean_version", toJson Lean.versionString),
    ("entry_modules", toJson cfg.moduleNames),
    ("imported_modules", toJson (importedModules.mergeSort (· < ·))),
    ("audited_closure_declarations", toJson seen.size),
    ("paper_declaration_count", toJson paperDeclCount),
    ("paper_theorem_count", toJson paperTheoremCount),
    ("paper_expr_nodes", toJson paperExprNodes),
    ("direct_package_modules", toJson (directPackageModules.toList.mergeSort (· < ·))),
    ("direct_package_declarations", toJson (directPackageDecls.toList.map Name.toString |>.mergeSort (· < ·))),
    ("transitive_package_modules", toJson (transitivePackageModules.toList.mergeSort (· < ·))),
    ("transitive_package_declarations", toJson (transitivePackageDecls.toList.mergeSort (· < ·))),
    ("axioms", Json.mkObj [
      ("core_axioms", toJson (coreAxioms.toList.mergeSort (· < ·))),
      ("declared_assumption_axioms", toJson (declaredAssumptions.toList.mergeSort (· < ·))),
      ("declared_assumption_details", Json.arr assumptionDetails),
      ("untracked_or_sorry_axioms", toJson (untrackedOrSorry.toList.mergeSort (· < ·))),
      ("unsafe_dependencies", toJson (unsafeDeps.toList.mergeSort (· < ·))),
      ("clean_kernel_axioms", toJson cleanKernel),
      ("unconditional_core_only", toJson (cleanKernel && declaredAssumptions.isEmpty))]),
    ("declarations", Json.arr paperDecls),
    ("verification", toJson "lean_kernel_environment_audit")]

end MAAMExternalAudit

unsafe def main (args : List String) : IO UInt32 := do
  let [input, output] := args
    | throw <| IO.userError "usage: ExternalAudit.lean INPUT_JSON OUTPUT_JSON"
  let config ← IO.ofExcept <| Json.parse (← IO.FS.readFile input)
  let cfg : MAAMExternalAudit.Config ← IO.ofExcept (fromJson? config)
  if cfg.moduleNames.isEmpty then
    throw <| IO.userError "moduleNames must be nonempty"
  initSearchPath (← findSysroot)
  enableInitializersExecution
  let imports := cfg.moduleNames.toArray.map (fun m => { module := m.toName : Import })
  let env ← importModules imports {} (leakEnv := true) (loadExts := true)
  let result ← MAAMExternalAudit.audit env cfg
  IO.FS.writeFile output result.pretty
  return 0

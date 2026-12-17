/- Standalone Challenge-Solution equivalence, stratified axiom, reachability,
   dead-declaration, and source-token auditor for the compress-lean-proofs skill.
   Zero dependency on MAAM; compatible with Lean 4.24+ and external Lake libraries. -/
import Lean

open Lean Meta
set_option maxRecDepth 1000000
set_option maxHeartbeats 0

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
  autoDiscoverTargets : Option Bool := none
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

def exprChildren : Expr → Array Expr
  | .app f x => #[f, x]
  | .lam _ t b _ | .forallE _ t b _ => #[t, b]
  | .letE _ t v b _ => #[t, v, b]
  | .mdata _ x | .proj _ _ x => #[x]
  | _ => #[]

def natLog2Float (n : Nat) : Float :=
  if n == 0 then 0.0
  else
    let b := n.log2
    let shift := if b > 48 then b - 48 else 0
    let top := n >>> shift
    Float.ofNat shift + (Float.log (Float.ofNat top) / Float.log 2.0)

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

def isPartialDefStub (env : Environment) (name : Name) (info : ConstantInfo) : Bool :=
  match info with
  | .opaqueInfo _ => (env.find? (name ++ `_unsafe_rec)).isSome
  | _ => false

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

def hasLocalModifier (cmd : Syntax) : Bool :=
  if h : 2 < cmd.getArgs.size then
    let attrKind := cmd.getArgs[2]
    attrKind.getKind == `Lean.Parser.Term.attrKind &&
      attrKind.getArgs.any fun arg =>
        arg.getKind == `Lean.Parser.Term.local ||
        arg.getArgs.any (·.getKind == `Lean.Parser.Term.local)
  else
    false

def countSourceTokens (env : Environment) (path text : String) : IO (Nat × Nat × Nat) := do
  let inputCtx := Parser.mkInputContext text path
  let (header, initial, messages) ← Parser.parseHeader inputCtx
  if messages.hasErrors then
    throw <| IO.userError s!"source header failed to parse: {path}"
  let headerStarts := uniquePositions (leaves header)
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
      let localSyntax :=
        (kind.endsWith ".notation" || kind.endsWith ".mixfix" || kind.endsWith ".syntax") &&
        hasLocalModifier cmd
      if ["Lean.Parser.Command.namespace", "Lean.Parser.Command.section",
          "Lean.Parser.Command.noncomputableSection", "Lean.Parser.Command.end",
          "Lean.Parser.Command.open", "Lean.Parser.Command.set_option"].contains kind ||
          localSyntax then
        Lean.Elab.Frontend.elabCommandAtFrontend cmd
        Lean.Elab.Frontend.setMessages {}
      if Parser.isTerminalCommand cmd then break
      if next.pos <= old.pos then
        throw <| IO.userError s!"source parser made no progress: {path}"
    return commands
  let (commands, _) ← (action.run { inputCtx }).run
    { commandState := Lean.Elab.Command.mkState env {} {}, parserState := initial, cmdPos := 0 }
  let cmdStarts := uniquePositions <| commands.foldl (fun a cmd => a ++ leaves cmd) #[]
  let allStarts := uniquePositions (headerStarts ++ cmdStarts)
  return (headerStarts.size, cmdStarts.size, allStarts.size)

def isDeclaredAssumption (cfg : Config) (axName modName : String) : Bool :=
  (cfgDeclaredAssumptionAxioms cfg).contains axName ||
  matchesAnyPrefix axName (cfgDeclaredAssumptionPrefixes cfg) ||
  matchesAnyPrefix modName (cfgDeclaredAssumptionPrefixes cfg)

def constUsedNames (info : ConstantInfo) : Array Name :=
  let s := info.type.getUsedConstants
  match info.value? (allowOpaque := true) with
  | some v => s ++ v.getUsedConstants
  | none => s

def moduleConstants (env : Environment) (modSet : Std.HashSet String) :
    Array (Name × ConstantInfo) := Id.run do
  let mut out : Array (Name × ConstantInfo) := #[]
  let modNames := env.header.moduleNames
  let modData := env.header.moduleData
  for idx in [:modNames.size] do
    if modSet.contains modNames[idx]!.toString then
      for name in modData[idx]!.constNames do
        if let some info := env.find? name then
          out := out.push (name, info)
  return out

def reverseImportClosure (env : Environment) (seedMods : Std.HashSet String) :
    Std.HashSet String := Id.run do
  let modNames := env.header.moduleNames
  let modData := env.header.moduleData
  let mut revEdges : Std.HashMap String (Array String) := {}
  for idx in [:modNames.size] do
    let m := modNames[idx]!.toString
    for imp in modData[idx]!.imports do
      let dep := imp.module.toString
      revEdges := revEdges.insert dep ((revEdges.getD dep #[]).push m)
  let mut seen : Std.HashSet String := {}
  let mut queue : Array String := seedMods.toList.toArray
  while !queue.isEmpty do
    let cur := queue.back!
    queue := queue.pop
    if seen.contains cur then continue
    seen := seen.insert cur
    for user in revEdges.getD cur #[] do
      if !seen.contains user then
        queue := queue.push user
  return seen

def reachableFromScoped (env : Environment) (roots : List Name)
    (allowedMods : Std.HashSet String) : Std.HashSet Name := Id.run do
  let mut queue : Array Name := roots.toArray
  let mut seen : Std.HashSet Name := {}
  while !queue.isEmpty do
    let name := queue.back!
    queue := queue.pop
    if seen.contains name then continue
    if !(allowedMods.contains (moduleOf env name)) then continue
    seen := seen.insert name
    let some info := env.find? name | continue
    for dep in constUsedNames info do
      if !seen.contains dep then
        queue := queue.push dep
  return seen

def reachableFull (env : Environment) (roots : List Name) : Std.HashSet Name := Id.run do
  let mut queue : Array Name := roots.toArray
  let mut seen : Std.HashSet Name := {}
  while !queue.isEmpty do
    let name := queue.back!
    queue := queue.pop
    if seen.contains name then continue
    seen := seen.insert name
    let some info := env.find? name | continue
    for dep in constUsedNames info do
      if !seen.contains dep then
        queue := queue.push dep
  return seen

def isUserDecl (name : Name) : Bool :=
  if !name.isInternal then true
  else if isPrivateName name then !(privateToUserName name).isInternal
  else false

def displayDeclName (name : Name) : String :=
  if isPrivateName name then (privateToUserName name).toString else name.toString

def peelForall : Expr → Expr
  | .forallE _ _ b _ => peelForall b
  | .mdata _ b => peelForall b
  | e => e

def andArity : Expr → Nat
  | .app (.app (.const ``And _) _) rhs => 1 + andArity rhs
  | .mdata _ b => andArity b
  | _ => 1

def returnShapeOf (ty : Expr) : String × Nat :=
  let body := peelForall ty
  match body.getAppFn with
  | .const ``And _ => ("and", andArity body)
  | .const ``Iff _ => ("iff", 2)
  | .const ``Exists _ => ("exists", 2)
  | _ => ("other", 1)

def appHeadConst? : Expr → Option Name
  | .mdata _ b => appHeadConst? b
  | e =>
    match e.getAppFn with
    | .const n _ => some n
    | _ => none

structure UsageTracker where
  -- callee declaration name -> set of usage tags ("left", "right", "mp", "mpr", "whole")
  declUses : Std.HashMap Name (Std.HashSet String) := {}
  -- structure inductive name -> set of used field indices
  structFieldUses : Std.HashMap Name (Std.HashSet Nat) := {}

def UsageTracker.addDeclUse (st : UsageTracker) (callee : Name) (tag : String) : UsageTracker :=
  let prev := st.declUses.getD callee {}
  { st with declUses := st.declUses.insert callee (prev.insert tag) }

def UsageTracker.addFieldUse (st : UsageTracker) (structName : Name) (idx : Nat) : UsageTracker :=
  let prev := st.structFieldUses.getD structName {}
  { st with structFieldUses := st.structFieldUses.insert structName (prev.insert idx) }

def collectUsageInExpr (env : Environment) (auditedSet : Std.HashSet Name)
    (root : Expr) (init : UsageTracker) : UsageTracker := Id.run do
  let mut st := init
  let mut seen : Std.HashSet ExprStructEq := {}
  let mut pending : Array Expr := #[root]
  let mut projectedTargets : Std.HashSet ExprStructEq := {}
  while !pending.isEmpty do
    let e := pending.back!
    pending := pending.pop
    if seen.contains ⟨e⟩ then continue
    seen := seen.insert ⟨e⟩
    match e with
    | .mdata _ v =>
      pending := pending.push v
    | .proj sName idx target =>
      st := st.addFieldUse sName idx
      if let some callee := appHeadConst? target then
        if auditedSet.contains callee then
          projectedTargets := projectedTargets.insert ⟨target⟩
          if sName == ``And then
            st := st.addDeclUse callee (if idx == 0 then "left" else "right")
          else if sName == ``Iff then
            st := st.addDeclUse callee (if idx == 0 then "mp" else "mpr")
          else
            st := st.addDeclUse callee s!"proj:{idx}"
      pending := pending.push target
    | .app _ _ =>
      let fn := e.getAppFn
      let args := e.getAppArgs
      let mut handled := false
      if let .const fnName _ := fn then
        if let some projInfo := env.getProjectionFnInfo? fnName then
          if let some (.ctorInfo cinfo) := env.find? projInfo.ctorName then
            st := st.addFieldUse cinfo.induct projInfo.i
        if (fnName == ``And.left || fnName == ``And.right) && args.size >= 3 then
          let target := args[2]!
          if let some callee := appHeadConst? target then
            if auditedSet.contains callee then
              projectedTargets := projectedTargets.insert ⟨target⟩
              st := st.addDeclUse callee (if fnName == ``And.left then "left" else "right")
              for a in args do pending := pending.push a
              handled := true
        else if (fnName == ``Iff.mp || fnName == ``Iff.mpr) && args.size >= 3 then
          let target := args[2]!
          if let some callee := appHeadConst? target then
            if auditedSet.contains callee then
              projectedTargets := projectedTargets.insert ⟨target⟩
              st := st.addDeclUse callee (if fnName == ``Iff.mp then "mp" else "mpr")
              for a in args do pending := pending.push a
              handled := true
        else if (fnName == ``And.casesOn || fnName == ``And.rec) && args.size >= 5 then
          -- And.casesOn {a b} {motive} t (fun h1 h2 => body)
          let target := args[3]!
          let kont := args[4]!
          if let some callee := appHeadConst? target then
            if auditedSet.contains callee then
              match kont with
              | .lam _ _ (.lam _ _ body _) _ =>
                projectedTargets := projectedTargets.insert ⟨target⟩
                if body.hasLooseBVar 1 then st := st.addDeclUse callee "left"
                if body.hasLooseBVar 0 then st := st.addDeclUse callee "right"
                for a in args do pending := pending.push a
                handled := true
              | _ => pure ()
        else if auditedSet.contains fnName then
          if !(projectedTargets.contains ⟨e⟩) then
            st := st.addDeclUse fnName "whole"
          for a in args do pending := pending.push a
          handled := true
      if !handled then
        pending := pending.push fn
        for a in args do pending := pending.push a
    | .const n _ =>
      if auditedSet.contains n && !(projectedTargets.contains ⟨e⟩) then
        st := st.addDeclUse n "whole"
    | .lam _ t b _ | .forallE _ t b _ =>
      pending := pending.push t |>.push b
    | .letE _ t v b _ =>
      pending := pending.push t |>.push v |>.push b
    | _ => pure ()
  return st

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

  let auditedModSet : Std.HashSet String :=
    cfg.auditedModules.foldl (fun s m => s.insert m) {}
  let allAuditedDecls := moduleConstants env auditedModSet
  let canReachAuditedMods := reverseImportClosure env auditedModSet

  let effectiveTargets : List TargetSpec ←
    if !cfg.targets.isEmpty then
      pure cfg.targets
    else if cfg.autoDiscoverTargets.getD false then
      let mut found : List String := []
      for (name, info) in allAuditedDecls do
        if !name.isInternal && !isPrivateName name then
          if let .thmInfo _ := info then
            let rangeOpt := declRangeExt.find? (level := .exported) env name <|>
              declRangeExt.find? (level := .server) env name
            if rangeOpt.isSome then
              found := name.toString :: found
      let sortedFound := found.mergeSort (· < ·)
      if sortedFound.isEmpty then
        throw <| IO.userError "autoDiscoverTargets found no public named theorems in auditedModules"
      pure (sortedFound.map fun n => { name := n })
    else
      throw <| IO.userError "targets must be nonempty unless autoDiscoverTargets is true"

  -- Audit each target theorem and record its reachable dependency set.
  let mut targetRows : Array Json := #[]
  let mut perTargetReach : List (String × Std.HashSet Name) := []
  let mut allTargetRoots : List Name := []
  let mut allTargetSigSeeds : List Name := []
  let mut allGoalsPreserved : Bool := true

  for target in effectiveTargets do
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

    let sigStats := alphaExprDagStats info.type
    let sigNodes := sigStats.uniqueNodes
    allTargetSigSeeds := allTargetSigSeeds ++ sigStats.directConsts
    let (bodyNodes, bodyCompNodes, bodyCompLog2, directRefs) ← match info.value? (allowOpaque := true) with
      | some v =>
        let bs := alphaExprDagStats v
        pure (bs.uniqueNodes, bs.compoundUniqueNodes, bs.compoundTreeToDagLog2, bs.directConsts)
      | none =>
        allGoalsPreserved := false
        failureReasons := failureReasons ++ ["target has no proof value"]
        pure (0, 0, 0.0, [])

    let reach := reachableFromScoped env [tName] canReachAuditedMods
    perTargetReach := perTargetReach ++ [(target.name, reach)]
    allTargetRoots := allTargetRoots ++ [tName]
    let reachedAudited := (reach.toList.filter fun n =>
      isUserDecl n && auditedModSet.contains (moduleOf env n)).map Name.toString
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
      ("signature_alpha_dag_nodes", toJson sigNodes),
      ("proof_alpha_dag_nodes", toJson bodyNodes),
      ("proof_compound_expr_nodes", toJson bodyCompNodes),
      ("proof_compound_tree_to_dag_log2", toJson bodyCompLog2),
      ("direct_proof_dependencies", toJson (directRefs.map Name.toString |>.mergeSort (· < ·))),
      ("reachable_audited_declarations", toJson reachedAudited)]

  let sigReach := reachableFromScoped env allTargetSigSeeds canReachAuditedMods
  let rootSet : Std.HashSet Name := allTargetRoots.foldl (fun s n => s.insert n) {}

  -- Audit axioms and unsafe dependencies across auditedModules and all target closures (single pass).
  let mut auditRoots : List Name := allTargetRoots
  for (name, _) in allAuditedDecls do
    auditRoots := name :: auditRoots
  let fullClosure := reachableFull env auditRoots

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

  -- Inventory declarations in auditedModules (including reachability, role, projections, and line ranges).
  let mut declRows : Array Json := #[]
  let mut moduleNodes : Std.HashMap String Nat := {}
  for mod in cfg.auditedModules do
    moduleNodes := moduleNodes.insert mod 0

  let mut auditedConstants : List (Name × ConstantInfo) := []
  let mut auditedSet : Std.HashSet Name := {}
  for (name, info) in allAuditedDecls do
    if isUserDecl name then
      auditedConstants := (name, info) :: auditedConstants
      auditedSet := auditedSet.insert name
  let sortedConstants := auditedConstants.mergeSort (fun a b => a.1.toString < b.1.toString)

  -- Collect projection / conjunct / structure-field usage across all live audited declarations.
  let mut usage : UsageTracker := {}
  for (name, info) in sortedConstants do
    let reachedBy := (perTargetReach.filter fun (_, r) => r.contains name).map (·.1)
    if !reachedBy.isEmpty then
      usage := collectUsageInExpr env auditedSet info.type usage
      if let some v := info.value? (allowOpaque := true) then
        usage := collectUsageInExpr env auditedSet v usage

  for (name, info) in sortedConstants do
    let mod := moduleOf env name
    let sigStats := alphaExprDagStats info.type
    let sigNodes := sigStats.uniqueNodes
    let sigRefs := sigStats.directConsts
    let valStatsOpt := (info.value? (allowOpaque := true)).map alphaExprDagStats
    let valNodes := valStatsOpt.map (·.uniqueNodes) |>.getD 0
    let valCompNodes := valStatsOpt.map (·.compoundUniqueNodes) |>.getD 0
    let valCompLog2 := valStatsOpt.map (·.compoundTreeToDagLog2) |>.getD 0.0
    let valRefs := valStatsOpt.map (·.directConsts) |>.getD []
    let prev := moduleNodes.getD mod 0
    moduleNodes := moduleNodes.insert mod (prev + sigNodes + valNodes)
    let reachedBy := (perTargetReach.filter fun (_, r) => r.contains name).map (·.1)
    let role : String :=
      if rootSet.contains name then "root_target"
      else if sigReach.contains name then "statement_pinned"
      else if !reachedBy.isEmpty then "open_intermediate"
      else "dead"
    let rangeOpt := declRangeExt.find? (level := .exported) env name <|>
      declRangeExt.find? (level := .server) env name
    let (startLine, endLine) := match rangeOpt with
      | some r => (some r.range.pos.line, some r.range.endPos.line)
      | none => (none, none)
    let mut directSet : Std.HashSet String := {}
    for dep in sigRefs ++ valRefs do
      directSet := directSet.insert dep.toString
    let mut sigDepSet : Std.HashSet String := {}
    for dep in sigRefs do
      sigDepSet := sigDepSet.insert dep.toString
    let mut valDepSet : Std.HashSet String := {}
    for dep in valRefs do
      valDepSet := valDepSet.insert dep.toString
    let (retShape, retArity) := returnShapeOf info.type
    let usedProj := (usage.declUses.getD name {}).toList.mergeSort (· < ·)
    let structFields : List String :=
      if isStructure env name then
        (getStructureFields env name).toList.map Name.toString
      else []
    let usedFieldIdxs := usage.structFieldUses.getD name {}
    let unusedFields : List String := Id.run do
      let mut out : List String := []
      let mut idx := 0
      for fname in structFields do
        if !(usedFieldIdxs.contains idx) then
          out := out ++ [fname]
        idx := idx + 1
      return out
    declRows := declRows.push <| Json.mkObj [
      ("name", toJson name.toString),
      ("display_name", toJson (displayDeclName name)),
      ("is_private", toJson (isPrivateName name)),
      ("is_partial_def", toJson (isPartialDefStub env name info)),
      ("module", toJson mod),
      ("kind", toJson (kindOf info)),
      ("role", toJson role),
      ("type_key", toJson (typeKey info.type)),
      ("expr_nodes", toJson (sigNodes + valNodes)),
      ("alpha_kernel_dag_nodes", toJson (sigNodes + valNodes)),
      ("signature_expr_nodes", toJson sigNodes),
      ("value_expr_nodes", toJson valNodes),
      ("signature_alpha_dag_nodes", toJson sigNodes),
      ("value_alpha_dag_nodes", toJson valNodes),
      ("value_compound_expr_nodes", toJson valCompNodes),
      ("compound_tree_to_dag_log2", toJson valCompLog2),
      ("return_shape", toJson retShape),
      ("return_arity", toJson retArity),
      ("used_projections", toJson usedProj),
      ("structure_fields", toJson structFields),
      ("unused_structure_fields", toJson unusedFields),
      ("direct_dependencies", toJson (directSet.toList.mergeSort (· < ·))),
      ("signature_dependencies", toJson (sigDepSet.toList.mergeSort (· < ·))),
      ("value_dependencies", toJson (valDepSet.toList.mergeSort (· < ·))),
      ("reachable_from_targets", toJson reachedBy),
      ("is_dead", toJson reachedBy.isEmpty),
      ("start_line", toJson startLine),
      ("end_line", toJson endLine)]

  -- Measure source tokens & UTF-8 bytes for each supplied source file.
  let mut sourceRows : Array Json := #[]
  for src in cfgSources cfg do
    let text ← IO.FS.readFile src.path
    let (hdrToks, codeToks, allToks) ← countSourceTokens env src.path text
    let modDag := moduleNodes.getD src.moduleName 0
    sourceRows := sourceRows.push <| Json.mkObj [
      ("module", toJson src.moduleName),
      ("module_code_tokens", toJson codeToks),
      ("header_tokens", toJson hdrToks),
      ("source_tokens", toJson allToks),
      ("source_utf8_bytes", toJson text.utf8ByteSize),
      ("alpha_kernel_dag_nodes", toJson modDag),
      ("expr_nodes", toJson modDag)]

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

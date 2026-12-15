/- Discover types, dependencies, and UTF-8 byte spans of named outer `have` tactics.
   Supports both standalone proof-term files (`termPath`) and full Lean source files
   (`sourcePath`, returning file-relative UTF-8 byte offsets). -/
import Lean

open Lean Meta

namespace CompressSites

structure Input where
  theoremName : String
  termPath : Option String := none
  sourcePath : Option String := none
  deriving FromJson

structure Config where
  entry : String
  proofs : Array Input
  deriving FromJson

structure Span where
  name : Name
  start : Nat
  stop : Nat
  afterName : Nat
  deriving Inhabited

def haveSpan (tactic : Syntax) : Option Span := do
  guard (tactic.getKind == ``Parser.Tactic.tacticHave__)
  let decl := tactic[2][0]
  guard (decl.getKind == ``Parser.Term.letIdDecl)
  let name := decl[0][0]
  guard name.isIdent
  guard (!decl[2].getArgs.isEmpty)
  return {
    name := name.getId
    start := (← tactic.getPos?).byteIdx
    stop := (← tactic.getTailPos?).byteIdx
    afterName := (← name.getTailPos?).byteIdx
  }

partial def findByTactic (stx : Syntax) : Option Syntax :=
  if stx.getKind == ``Parser.Term.byTactic then some stx
  else stx.getArgs.findSome? findByTactic

def spansFromTerm (stx : Syntax) : Array Span :=
  match findByTactic stx with
  | some byStx =>
    if byStx.getArgs.size > 1 && byStx[1].getArgs.size > 0 &&
        byStx[1][0].getKind == ``Parser.Tactic.tacticSeq1Indented then
      byStx[1][0][0].getArgs.filterMap haveSpan
    else #[]
  | none => #[]

partial def leaves (stx : Syntax) : Array Nat :=
  match stx with
  | .missing => #[]
  | .atom (.original _ pos _ _) _ => #[pos.byteIdx]
  | .ident (.original _ pos _ _) _ _ _ => #[pos.byteIdx]
  | .node _ _ args => args.foldl (fun a s => a ++ leaves s) #[]
  | _ => #[]

partial def findDeclarationAt (selected : Nat) (stx : Syntax) : Option Syntax :=
  if stx.getKind.toString == "Lean.Parser.Command.declaration" then
    let pos := (leaves stx).qsort (· < ·)
    if !pos.isEmpty && pos[0]! <= selected && selected <= pos.back! then some stx else none
  else
    stx.getArgs.findSome? (findDeclarationAt selected)

partial def findSimpleValue (stx : Syntax) : Option Syntax :=
  if stx.getKind.toString == "Lean.Parser.Command.declValSimple" then some stx
  else stx.getArgs.findSome? findSimpleValue

def spansFromSource (env : Environment) (theoremName : Name) (sourcePath : String) : IO (Array Span) := do
  let text ← IO.FS.readFile sourcePath
  let inputCtx := Parser.mkInputContext text sourcePath
  let (_, initial, messages) ← Parser.parseHeader inputCtx
  if messages.hasErrors then
    return #[]
  let range := declRangeExt.find? (level := .exported) env theoremName <|>
    declRangeExt.find? (level := .server) env theoremName
  let some range := range | return #[]
  let selected := (inputCtx.fileMap.ofPosition range.selectionRange.pos).byteIdx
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
      if msgs.hasErrors || next.recovering then break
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
      if next.pos <= old.pos then break
    return commands
  let (commands, _) ← (action.run { inputCtx }).run
    { commandState := Lean.Elab.Command.mkState env {} {}, parserState := initial, cmdPos := 0 }
  for cmd in commands do
    let pos := (leaves cmd).qsort (· < ·)
    if pos.isEmpty then continue
    if pos[0]! <= selected && selected <= pos.back! then
      let targetStx := (findDeclarationAt selected cmd).getD cmd
      if let some declVal := findSimpleValue targetStx then
        return spansFromTerm declVal
  return #[]

-- Keep constants and universe levels, but suppress binder names and elaborator annotations.
partial def normalize : Expr → Expr
  | .lam _ t b _ => .lam .anonymous (normalize t) (normalize b) .default
  | .forallE _ t b _ => .forallE .anonymous (normalize t) (normalize b) .default
  | .letE _ t v b _ => .letE .anonymous (normalize t) (normalize v) (normalize b) false
  | .mdata _ b => normalize b
  | .proj n i b => .proj n i (normalize b)
  | .app f x => .app (normalize f) (normalize x)
  | other => other

def key (vars : Array Expr) (e : Expr) : String :=
  (repr (normalize (e.abstract vars))).pretty

def closure (locals : Array LocalDecl) (refs : CollectFVars.State) : Array LocalDecl := Id.run do
  let mut refs := refs
  let mut result := #[]
  for decl in locals.reverse do
    if refs.fvarSet.contains decl.fvarId then
      result := result.push decl
      refs := collectFVars refs decl.type
  return result.reverse

def references (id : FVarId) (e : Expr) : Bool :=
  (collectFVars {} e).fvarSet.contains id

def site (locals later : Array LocalDecl) (decl : LocalDecl) (span : Span)
    (body : Expr) : MetaM (Option Json) := do
  let some value := decl.value? | return none
  if !(← isProp decl.type) then return none
  let support := closure locals (collectFVars {} decl.type)
  let vars := support.map (·.toExpr)
  let signature := (support.map fun d => key vars d.type).push (key vars decl.type)
  let parameters := closure locals (collectFVars (collectFVars {} decl.type) value)
  let mut binders := #[]
  let mut eligible := true
  for param in parameters do
    let index := vars.idxOf? param.toExpr
    let abstracted := param.type.abstract vars
    if index.isNone && abstracted.hasFVar then eligible := false
    binders := binders.push <| Json.mkObj [
      ("name", toJson param.userName.toString), ("type", toJson (← ppExpr param.type).pretty),
      ("index", toJson index), ("key", toJson (key vars param.type))]
  let options := locals.filter fun d => !(d.type.abstract vars).hasFVar
  let context := options.map fun d => Json.mkObj [
    ("name", toJson d.userName.toString), ("key", toJson (key vars d.type))]
  let refs := references decl.fvarId
  let users := later.filter fun d => refs d.type || d.value?.any refs
  let inBody := refs body
  return some <| Json.mkObj [
    ("name", toJson span.name.toString), ("start", toJson span.start),
    ("stop", toJson span.stop), ("after_name", toJson span.afterName),
    ("live", toJson (inBody || !users.isEmpty)), ("shape", toJson signature),
    ("in_body", toJson inBody), ("users", toJson (users.map (·.userName.toString))),
    ("type", toJson (← ppExpr decl.type).pretty), ("term", toJson (← ppExpr value).pretty),
    ("support", toJson (support.map (·.userName.toString))), ("context", toJson context),
    ("binders", toJson binders), ("eligible", toJson eligible)]

def inspect (env : Environment) (input : Input) : IO (Array Json) := do
  let ranges ← match input.termPath, input.sourcePath with
    | some path, _ =>
      let stx ← IO.ofExcept <| Parser.runParserCategory env `term (← IO.FS.readFile path)
      pure (spansFromTerm stx)
    | none, some path =>
      spansFromSource env input.theoremName.toName path
    | none, none =>
      throw <| IO.userError s!"proof input {input.theoremName} requires termPath or sourcePath"
  let some info := env.find? input.theoremName.toName
    | throw <| IO.userError s!"missing theorem {input.theoremName}"
  let some value := info.value? (allowOpaque := true)
    | throw <| IO.userError s!"missing proof value for {input.theoremName}"
  let fileLabel := input.termPath.getD (input.sourcePath.getD "<proof>")
  let action : MetaM (Array Json) :=
    lambdaLetTelescope value (preserveNondepLet := false) fun xs body => do
      let declarations ← xs.mapM fun x => x.fvarId!.getDecl
      let mut result := #[]
      for i in [:declarations.size] do
        let decl := declarations[i]!
        let found := ranges.filter (·.name == decl.userName)
        if found.size != 1 || (declarations.filter (·.userName == decl.userName)).size != 1 then continue
        if let some row ← site (declarations.extract 0 i) (declarations.extract (i+1) declarations.size)
            decl found[0]! body then
          result := result.push row
      return result
  let (rows, _, _) ← action.toIO { fileName := fileLabel, fileMap := default } { env }
  return rows

end CompressSites

unsafe def main (args : List String) : IO UInt32 := do
  let [config, output] := args | throw <| IO.userError "usage: RefactorSites.lean INPUT OUTPUT"
  let cfg : CompressSites.Config ← IO.ofExcept <| (Json.parse (← IO.FS.readFile config)).bind fromJson?
  initSearchPath (← findSysroot)
  enableInitializersExecution
  let env ← importModules #[{ module := cfg.entry.toName }] {} (leakEnv := true) (loadExts := true)
  let rows ← cfg.proofs.mapM fun p => CompressSites.inspect env p
  IO.FS.writeFile output (toJson rows).compress
  return 0

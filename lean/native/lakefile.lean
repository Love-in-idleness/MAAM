import Lake
open Lake DSL

package maam_export

lean_exe «maam-export» where
  root := `Export
  supportInterpreter := true

import Base
import Tasks.Restriction

namespace Proofs.Restriction
theorem solve : Tasks.restriction :=
by
  intro A G H a g h f hf u hu himage
  have hone : f g.one = h.one := by
    calc
      f g.one = h.mul (f g.one) h.one := (h.mul_one _).symm
      _ = h.mul (f g.one) (f (u a.one)) :=
        congrArg (fun z => h.mul (f g.one) z) (himage a.one).symm
      _ = f (g.mul g.one (u a.one)) := (hf _ _).symm
      _ = f (u a.one) := congrArg f (g.one_mul _)
      _ = h.one := himage _
  have hmul : ∀ x y : {x : G // f x = h.one},
      f (g.mul x.val y.val) = h.one := by
    intro x y
    calc
      f (g.mul x.val y.val) = h.mul (f x.val) (f y.val) := hf _ _
      _ = h.mul h.one (f y.val) :=
        congrArg (fun z => h.mul z (f y.val)) x.property
      _ = h.mul h.one h.one := congrArg (h.mul h.one) y.property
      _ = h.one := h.one_mul _
  have hinv : ∀ x : {x : G // f x = h.one},
      f (g.inv x.val) = h.one := by
    intro x
    calc
      f (g.inv x.val) = h.mul (f (g.inv x.val)) h.one :=
        (h.mul_one _).symm
      _ = h.mul (f (g.inv x.val)) (f x.val) :=
        congrArg (fun z => h.mul (f (g.inv x.val)) z) x.property.symm
      _ = f (g.mul (g.inv x.val) x.val) := (hf _ _).symm
      _ = f g.one := congrArg f (g.inv_mul _)
      _ = h.one := hone
  let k : Foundation.Group {x : G // f x = h.one} := {
    one := ⟨g.one, hone⟩
    mul := fun x y => ⟨g.mul x.val y.val, hmul x y⟩
    inv := fun x => ⟨g.inv x.val, hinv x⟩
    one_mul := by
      intro x
      apply Subtype.ext
      exact g.one_mul x.val
    mul_one := by
      intro x
      apply Subtype.ext
      exact g.mul_one x.val
    mul_assoc := by
      intro x y z
      apply Subtype.ext
      exact g.mul_assoc x.val y.val z.val
    inv_mul := by
      intro x
      apply Subtype.ext
      exact g.inv_mul x.val
  }
  let v : A → {x : G // f x = h.one} := fun x => ⟨u x, himage x⟩
  refine ⟨k, v, ?_, ?_, ?_, ?_, ?_⟩
  · intro x
    rfl
  · intro x y
    apply Subtype.ext
    exact hu x y
  · rfl
  · intro x y
    rfl
  · intro x
    rfl

end Proofs.Restriction

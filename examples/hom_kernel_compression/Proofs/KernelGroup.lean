import Base
import Tasks.KernelGroup

namespace Proofs.KernelGroup
theorem solve : Tasks.kernelGroup :=
by
  intro G H g h f hf
  have cancel (a b c : H) (he : h.mul a b = h.mul a c) : b = c := by
    have hi := congrArg (fun z => h.mul (h.inv a) z) he
    simpa only [← h.mul_assoc, h.inv_mul, h.one_mul] using hi
  have hone : f g.one = h.one := by
    apply cancel (f g.one)
    calc
      h.mul (f g.one) (f g.one) = f (g.mul g.one g.one) := (hf _ _).symm
      _ = f g.one := congrArg f (g.one_mul g.one)
      _ = h.mul (f g.one) h.one := (h.mul_one _).symm
  have hinv (x : G) (hx : f x = h.one) : f (g.inv x) = h.one := by
    calc
      f (g.inv x) = h.mul (f (g.inv x)) h.one := (h.mul_one _).symm
      _ = h.mul (f (g.inv x)) (f x) := congrArg (fun z => h.mul (f (g.inv x)) z) hx.symm
      _ = f (g.mul (g.inv x) x) := (hf _ _).symm
      _ = f g.one := congrArg f (g.inv_mul x)
      _ = h.one := hone
  let kone : {x : G // f x = h.one} := ⟨g.one, hone⟩
  let kmul : {x : G // f x = h.one} → {x : G // f x = h.one} →
      {x : G // f x = h.one} := fun x y =>
    ⟨g.mul x.val y.val, by rw [hf, x.property, y.property, h.one_mul]⟩
  let kinv : {x : G // f x = h.one} → {x : G // f x = h.one} :=
    fun x => ⟨g.inv x.val, hinv x.val x.property⟩
  let k : Foundation.Group {x : G // f x = h.one} := {
    one := kone
    mul := kmul
    inv := kinv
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
  exact ⟨k, rfl, (by intro x y; rfl), (by intro x; rfl)⟩

end Proofs.KernelGroup

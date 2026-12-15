import Base
import Tasks.Words

namespace Proofs.Words
theorem solve : Tasks.words :=
by
  intro G H g h f hf w
  have hone : f g.one = h.one := by
    have hid : f g.one = h.mul (f g.one) (f g.one) := by
      simpa only [g.one_mul] using hf g.one g.one
    calc
      f g.one = h.mul h.one (f g.one) := (h.one_mul _).symm
      _ = h.mul (h.mul (h.inv (f g.one)) (f g.one)) (f g.one) := by
        rw [h.inv_mul]
      _ = h.mul (h.inv (f g.one)) (h.mul (f g.one) (f g.one)) :=
        h.mul_assoc _ _ _
      _ = h.mul (h.inv (f g.one)) (f g.one) :=
        congrArg (h.mul (h.inv (f g.one))) hid.symm
      _ = h.one := h.inv_mul _
  have hinv : ∀ x, f x = h.one → f (g.inv x) = h.one := by
    intro x hx
    calc
      f (g.inv x) = h.mul (f (g.inv x)) h.one := (h.mul_one _).symm
      _ = h.mul (f (g.inv x)) (f x) :=
        congrArg (h.mul (f (g.inv x))) hx.symm
      _ = f (g.mul (g.inv x) x) := (hf _ _).symm
      _ = f g.one := congrArg f (g.inv_mul x)
      _ = h.one := hone
  induction w with
  | unit =>
      intro _
      exact hone
  | atom x =>
      intro hx
      exact hx
  | product x y ihx ihy =>
      intro hw
      change x.admissible (fun x => f x = h.one) ∧
        y.admissible (fun x => f x = h.one) at hw
      change f (g.mul (x.eval g) (y.eval g)) = h.one
      rw [hf, ihx hw.1, ihy hw.2, h.one_mul]
  | inverse x ih =>
      intro hw
      exact hinv (x.eval g) (ih hw)

end Proofs.Words

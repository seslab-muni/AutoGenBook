**Gradient descent as an iterative optimizer.**  The most basic approach to minimise a differentiable loss function $f:\mathbb{R}^d\to\mathbb{R}$ is to move the current parameter vector $x$ in the direction of steepest descent, i.e. opposite to the gradient $\nabla f(x)$.  A single iteration updates the parameters according to

$$x' = x - \varepsilon\,\nabla f(x),$$

where $\varepsilon>0$ is called the *learning rate* and controls how far the algorithm steps along the negative gradient direction [kb_goodfellow_kl12_page_80_1].  If $\varepsilon$ is too small the progress is slow; if it is too large the update may overshoot a minimum or cause divergence.

**Role of the learning rate.**  The learning rate can be kept constant, scheduled to decay, or adapted per‑parameter (e.g., AdaGrad, Adam).  For a fixed $\varepsilon$, classical analysis shows that when $f$ is convex and $L$‑smooth (i.e., its gradient is Lipschitz with constant $L$), choosing $0<\varepsilon<2/L$ guarantees that the sequence $\{x_k\}$ converges to the global minimiser $x^*$, and the objective values decay at a rate $O(1/k)$.  In practice, a diminishing schedule $\varepsilon_k\to0$ is often employed to balance rapid initial descent with fine‑grained final tuning.

**Convergence for convex objectives.**  For strictly convex functions the loss has a unique minimiser, and gradient descent converges linearly when the function is also strongly convex (i.e., $f(x)-f(x^*)\ge\frac{\mu}{2}\|x-x^*\|^2$ for some $\mu>0$).  Under these assumptions the distance to the optimum shrinks geometrically as $\|x_{k+1}-x^*\|\le(1-\varepsilon\mu)\|x_k-x^*\|$, provided $\varepsilon$ respects the smoothness bound.  This deterministic guarantee forms the theoretical baseline for more complex variants.

**Stochastic gradient descent (SGD).**  Computing the full gradient $\nabla f(x)$ can be prohibitive when $f$ is a sum over a large dataset, $f(x)=\frac{1}{n}\sum_{i=1}^n\ell_i(x)$.  Stochastic methods replace the exact gradient by an unbiased estimator based on a single example or a small mini‑batch:

$$g_k = \nabla \ell_{i_k}(x_k),\qquad \mathbb{E}[g_k\mid x_k]=\nabla f(x_k).$$

The update then reads $x_{k+1}=x_k- a_k g_k$, where $a_k$ is a step size that may vary with iteration.  If the step sizes satisfy the classic Robbins‑Monro conditions $\sum_{k=1}^\infty a_k = \infty$ and $\sum_{k=1}^\infty a_k^2 < \infty$, SGD converges in expectation for strongly convex objectives at a sublinear rate $O(1/k)$ [kb_bottou_mn34_page_5_0].  The first condition guarantees that the algorithm can keep moving far enough to reach the optimum, while the second ensures that the accumulated variance of the noisy gradients remains bounded.

**Mini‑batch gradient descent.**  A practical compromise between full‑batch and pure SGD is to average the gradient over a batch of $B$ examples:

$$g_k = \frac{1}{B}\sum_{i\in\mathcal{B}_k}\nabla \ell_i(x_k).$$

Mini‑batches reduce the variance of the stochastic estimate without incurring the full cost of a complete pass through the data.  The same diminishing step‑size conditions that guarantee convergence for SGD also apply to mini‑batch updates, and the effective variance scales as $1/B$, often allowing larger learning rates and faster wall‑clock convergence.

**Practical considerations.**  Selecting $\varepsilon$ (or the schedule $a_k$) remains an art: common heuristics include a quick exponential decay $\varepsilon_k = \varepsilon_0\,\gamma^k$, a stepwise drop after a fixed number of epochs, or adaptive methods that scale $\varepsilon$ per coordinate based on past gradients.  Monitoring the loss on a validation set helps detect divergence caused by an overly aggressive rate.  When the loss surface is non‑convex, as in deep neural networks, the deterministic convergence guarantees no longer hold, yet the same update rule and learning‑rate principles guide empirical success.

**Summary.**  Gradient descent iteratively reduces a loss by stepping opposite the gradient, with the learning rate dictating step magnitude.  For convex and strongly convex losses, appropriate constant or diminishing rates ensure convergence to the global optimum.  Stochastic and mini‑batch variants replace the exact gradient with unbiased estimates, requiring diminishing step sizes that satisfy $\sum a_k = \infty$ and $\sum a_k^2 < \infty$ to achieve sublinear convergence in expectation [kb_bottou_mn34_page_5_0].  Understanding these mechanisms equips students to design stable optimisation routines for a wide range of machine‑learning models.

import dspy
from dspy.evaluate import Evaluate
from dspy.telemetry import logger
import os

# Configure Langfuse for Telemetry and Evals
os.environ["LANGFUSE_PUBLIC_KEY"] = "your_public_key"
os.environ["LANGFUSE_SECRET_KEY"] = "your_secret_key"

lm = dspy.OpenAI(model='gpt-4-turbo', max_tokens=1000)
dspy.settings.configure(lm=lm)

# 1. Day 2: DSPy Signature (Zero Prompt Engineering)
class AssessContractRisk(dspy.Signature):
    '''Evaluate a commercial contract clause for Tier-1 M&A liabilities. You must strictly classify the risk and extract the exact text. Do not hallucinate liabilities.'''
    
    contract_chunk = dspy.InputField(desc="The extracted contract text from the Neon vector database.")
    
    reasoning = dspy.OutputField(desc="Step-by-step legal reasoning based on the Khaitan framework.")
    risk_category = dspy.OutputField(desc="Must be exactly one of: Condition Precedent, Condition Subsequent, Specific Indemnity, Change of Control, Restrictive Covenant, or None.")
    extracted_liability = dspy.OutputField(desc="The exact verbatim substring from the contract_chunk that creates the liability. If None, output 'N/A'.")
    confidence_score = dspy.OutputField(desc="Float between 0.0 and 1.0 indicating certainty.")

# 2. The Evaluation Module
class RiskNodeEvaluator(dspy.Module):
    def __init__(self):
        super().__init__()
        self.assess = dspy.ChainOfThought(AssessContractRisk)
        
    def forward(self, contract_chunk):
        return self.assess(contract_chunk=contract_chunk)

# 3. The Strict AI Eval Metric (The Evals Harness)
def risk_eval_metric(example, pred, trace=None):
    '''
    Strict Python evaluation metric to prevent AI hallucination.
    Penalizes false positives heavily (hallucinating a risk that isn't there).
    '''
    # Check 1: Did the model hallucinate a category?
    valid_categories = ["Condition Precedent", "Condition Subsequent", "Specific Indemnity", "Change of Control", "Restrictive Covenant", "None"]
    if pred.risk_category not in valid_categories:
        return False

    # Check 2: False Positive Penalty (Hallucination check)
    if example.risk_category == "None" and pred.risk_category != "None":
        return False # Zero tolerance for hallucinating liabilities
        
    # Check 3: Verbatim Extraction (Groundedness)
    if pred.risk_category != "None":
        if pred.extracted_liability not in pred.contract_chunk:
            return False # The liability must exist in the source text exactly

    # Check 4: Correct Classification
    category_match = example.risk_category == pred.risk_category
    return category_match

# 4. Human-in-the-Loop (HITL) Router
def human_in_the_loop_router(prediction):
    if float(prediction.confidence_score) < 0.85:
        print(f"[HITL ALERT] Routing clause to Senior Attorney Dashboard in Langfuse.")
        # Trigger Langfuse tagging for manual review
        return True
    return False

print("RiskNode DSPy Evaluator Initialized.")

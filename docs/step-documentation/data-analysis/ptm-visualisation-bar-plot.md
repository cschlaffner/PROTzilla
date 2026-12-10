# PTM Visualisation: Bar Plot

Maps post-translational modifications from the given PSM table to the protein sequence and compares their occurrence between groups from the selected metadata column. Only modified PSM rows with $\operatorname{PEP}_r < \tau$ are considered, where $\tau$ is the selected evidence-file threshold.

For PTM site $j$ and group $g$, the displayed frequency is

$$
f_{g,j}=\frac{1}{|S_g|}\sum_{s\in S_g}\mathbf{1}\{\text{PTM }j\text{ was detected in sample }s\},
$$

where $S_g$ is the set of samples in group $g$ in which the protein was measured, including samples without any detected site. Each bar represents $f_{g,j}$ on a scale from $0\%$ to $100\%$. PTM positions are shown along the FASTA sequence and the regions defined in the regions file; modification types and residue sites are selected through the PTM visualisation settings. The bars of each side of the sequence are spread over the whole width of the plot.

Optionally, the groups can be colored by another metadata column (e.g. cell lines by subtype): the group names and their bars then take the color of the group's value in that column, groups with the same value are shown next to each other, and a legend explains the colors. The colors come from `group_label_colors` in the PTM visualisation settings (keyed by the values of that column), or else from PROTzilla's color sequence.

## Implementation in PROTzilla

```python
--8<-- "backend/protzilla/data_analysis/ptm_visualization/ptm_bar_plot.py:create_bar_ptm_visualization"
```
